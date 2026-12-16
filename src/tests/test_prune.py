"""
Unit tests for Backup.prune() and Backup.toKeep(), and for the
prune-backups.py script's per-host failure isolation.

Covers:
- The rm command sent to the host connection uses `rm -f` (not `rm -vf`),
  so it works on BusyBox v1.01 as well as GNU coreutils.
- Dryrun mode uses `ls` / `echo` and never calls `rm`.
- prune() returns the correct count of deleted instances.
- toKeep() age-banding logic.
- Script-level: an unreachable host does not crash the run; remaining
  hosts are processed and schedule-tracker is updated correctly.
"""
import importlib.util
import os
from datetime import date, timedelta
from unittest.mock import MagicMock, patch
import sys

import pytest


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def make_stored_host():
	host = MagicMock()
	host.name = "aurora"
	host.connection = MagicMock()
	host.connection.run = MagicMock()
	return host


def make_backup(stored_host, instances):
	"""Create a Backup with the given list of (name, date, size, path) tuples."""
	# Import fresh each time so sys.modules noise from other tests doesn't matter
	from classes.backup import Backup
	b = Backup(stored_host, "source_host", "volume", "test_volume")
	for name, d, size, path in instances:
		b.addInstance(name, d, size, path)
	return b


# ---------------------------------------------------------------------------
# prune() — rm command format (the regression guard for #257)
# ---------------------------------------------------------------------------

class TestPruneRmCommand:
	"""Regression guard: rm must not use -v (BusyBox v1.01 rejects it)."""

	def setup_method(self):
		sys.modules.pop("classes.backup", None)

	def test_rm_does_not_use_v_flag(self):
		"""prune() must send `rm -f` not `rm -vf` to the stored host."""
		host = make_stored_host()
		# Two instances: one fresh (kept), one old enough to prune (28 days old, day 1 — not kept)
		old_date = date.today() - timedelta(days=28)
		# day=1 → 1 % 6 != 0 → not kept
		old_date = old_date.replace(day=1)
		fresh_date = date.today() - timedelta(days=1)
		b = make_backup(host, [
			("old", old_date, "100M", "/backups/old.tar.gz"),
			("fresh", fresh_date, "100M", "/backups/fresh.tar.gz"),
		])

		b.prune(dryrun=False)

		calls = host.connection.run.call_args_list
		assert len(calls) == 1, "Expected exactly one rm call"
		cmd = calls[0][0][0]
		assert "rm -f" in cmd, "rm must use -f flag (no -v)"
		assert "-vf" not in cmd, "rm must NOT include -v flag (BusyBox v1.01 rejects it)"
		assert "/backups/old.tar.gz" in cmd

	def test_dryrun_does_not_call_rm(self):
		"""prune(dryrun=True) must use ls/echo and never call rm."""
		host = make_stored_host()
		old_date = date.today() - timedelta(days=28)
		old_date = old_date.replace(day=1)
		fresh_date = date.today() - timedelta(days=1)
		b = make_backup(host, [
			("old", old_date, "100M", "/backups/old.tar.gz"),
			("fresh", fresh_date, "100M", "/backups/fresh.tar.gz"),
		])

		b.prune(dryrun=True)

		calls = host.connection.run.call_args_list
		assert len(calls) == 1
		cmd = calls[0][0][0]
		assert "rm" not in cmd, "dryrun must not call rm"
		assert "ls" in cmd or "echo" in cmd

	def test_prune_returns_correct_count(self):
		"""prune() returns the number of files actually deleted."""
		host = make_stored_host()
		# Three old instances, two of which should be pruned (day 1 and day 2 — both % 6 != 0)
		base = date.today() - timedelta(days=14)
		d1 = base.replace(day=1)
		d2 = base.replace(day=2)
		d3 = base.replace(day=6)   # 6 % 6 == 0 → kept
		b = make_backup(host, [
			("a", d1, "10M", "/backups/a.tar.gz"),
			("b", d2, "10M", "/backups/b.tar.gz"),
			("c", d3, "10M", "/backups/c.tar.gz"),
		])

		count = b.prune(dryrun=False)
		assert count == 2

	def test_prune_skips_all_fresh_instances(self):
		"""No rm calls when all instances are within the first week (always kept)."""
		host = make_stored_host()
		fresh1 = date.today() - timedelta(days=1)
		fresh2 = date.today() - timedelta(days=2)
		b = make_backup(host, [
			("a", fresh1, "10M", "/backups/a.tar.gz"),
			("b", fresh2, "10M", "/backups/b.tar.gz"),
		])

		count = b.prune(dryrun=False)
		assert count == 0
		host.connection.run.assert_not_called()

	def test_lone_instance_never_pruned(self):
		"""A backup with only one instance must never be deleted."""
		host = make_stored_host()
		very_old = date(2020, 1, 1)
		b = make_backup(host, [
			("only", very_old, "10M", "/backups/only.tar.gz"),
		])

		count = b.prune(dryrun=False)
		assert count == 0
		host.connection.run.assert_not_called()


# ---------------------------------------------------------------------------
# toKeep() — age-band logic
# ---------------------------------------------------------------------------

class TestToKeep:
	"""toKeep() must apply the documented age-banding rules."""

	def setup_method(self):
		sys.modules.pop("classes.backup", None)

	def _backup_with_two_instances(self, d1, d2):
		"""Helper: backup with two instances so lone-instance shortcut doesn't apply."""
		host = make_stored_host()
		return make_backup(host, [
			("a", d1, "10M", "/backups/a.tar.gz"),
			("b", d2, "10M", "/backups/b.tar.gz"),
		])

	def test_first_week_always_kept(self):
		"""Instances < 7 days old are always kept."""
		b = self._backup_with_two_instances(
			date.today() - timedelta(days=3),
			date.today() - timedelta(days=1),
		)
		for inst in b.instances:
			assert b.toKeep(inst) is True

	def test_week_1_to_5_keeps_multiples_of_6(self):
		"""Between 1 and 5 weeks: keep when day % 6 == 0."""
		base = date.today() - timedelta(weeks=2)
		d_kept = base.replace(day=6)
		d_pruned = base.replace(day=1)
		b = self._backup_with_two_instances(d_kept, d_pruned)
		inst_kept = next(i for i in b.instances if i["date"] == d_kept)
		inst_pruned = next(i for i in b.instances if i["date"] == d_pruned)
		assert b.toKeep(inst_kept) is True
		assert b.toKeep(inst_pruned) is False

	def test_week_5_to_52_keeps_sixth_of_month(self):
		"""Between 5 and 52 weeks: keep when day == 6."""
		base = date.today() - timedelta(weeks=10)
		d_kept = base.replace(day=6)
		d_pruned = base.replace(day=7)
		b = self._backup_with_two_instances(d_kept, d_pruned)
		inst_kept = next(i for i in b.instances if i["date"] == d_kept)
		inst_pruned = next(i for i in b.instances if i["date"] == d_pruned)
		assert b.toKeep(inst_kept) is True
		assert b.toKeep(inst_pruned) is False

	def test_over_52_weeks_keeps_sixth_of_january_only(self):
		"""After 52 weeks: keep only day==6, month==January."""
		d_kept = date(2023, 1, 6)
		d_pruned_wrong_day = date(2023, 1, 7)
		d_pruned_wrong_month = date(2023, 6, 6)
		b = self._backup_with_two_instances(d_kept, date(2023, 7, 6))
		# Manually create a three-instance backup to test all cases
		host = make_stored_host()
		b2 = make_backup(host, [
			("a", d_kept, "10M", "/backups/a.tar.gz"),
			("b", d_pruned_wrong_day, "10M", "/backups/b.tar.gz"),
			("c", d_pruned_wrong_month, "10M", "/backups/c.tar.gz"),
		])
		inst_a = next(i for i in b2.instances if i["date"] == d_kept)
		inst_b = next(i for i in b2.instances if i["date"] == d_pruned_wrong_day)
		inst_c = next(i for i in b2.instances if i["date"] == d_pruned_wrong_month)
		assert b2.toKeep(inst_a) is True
		assert b2.toKeep(inst_b) is False
		assert b2.toKeep(inst_c) is False


# ---------------------------------------------------------------------------
# prune-backups.py script — per-host failure isolation
# ---------------------------------------------------------------------------

def _stub_prune_modules():
	"""Inject MagicMock stubs for all external imports in prune-backups.py."""
	return {
		"loganne": MagicMock(),
		"schedule_tracker": MagicMock(),
		"classes.host": MagicMock(),
	}


def _import_prune_script(stubs):
	"""(Re-)import scripts/prune-backups.py with the given stubs active."""
	sys.modules.pop("scripts.prune-backups", None)
	sys.modules.pop("scripts", None)
	with patch.dict("sys.modules", stubs):
		spec = importlib.util.spec_from_file_location(
			"scripts.prune-backups",
			os.path.join(os.path.dirname(__file__), "..", "scripts", "prune-backups.py"),
		)
		module = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(module)
	return module


class TestPruneScript:
	"""Integration tests for the prune-backups.py script's per-host isolation."""

	def _get_module_and_stubs(self):
		stubs = _stub_prune_modules()
		module = _import_prune_script(stubs)
		return module, stubs

	def test_host_unreachable_does_not_crash_run(self):
		"""If getBackups() raises on one host, the script continues with remaining hosts."""
		module, stubs = self._get_module_and_stubs()

		host_bad = MagicMock()
		host_bad.domain = "salvare.l42.eu"
		host_bad.getBackups.side_effect = Exception("SSH connection refused")

		host_good = MagicMock()
		host_good.domain = "aurora.local"
		host_good.getBackups.return_value = []
		host_good.pruneStaleSnapshotPartials.return_value = 0

		stubs["classes.host"].Host.getAll.return_value = [host_bad, host_good]

		# Must not raise
		module.run()

		# Good host should still have been processed
		host_good.getBackups.assert_called_once()

	def test_unreachable_host_closes_connection(self):
		"""closeConnection() is called on an unreachable host so the SSH handle is released."""
		module, stubs = self._get_module_and_stubs()

		host_bad = MagicMock()
		host_bad.domain = "salvare.l42.eu"
		host_bad.getBackups.side_effect = Exception("No route to host")

		stubs["classes.host"].Host.getAll.return_value = [host_bad]

		module.run()

		host_bad.closeConnection.assert_called_once()

	def test_unreachable_host_records_failure(self):
		"""An unreachable host is included in the failures list passed to schedule-tracker."""
		module, stubs = self._get_module_and_stubs()

		host_bad = MagicMock()
		host_bad.domain = "salvare.l42.eu"
		host_bad.getBackups.side_effect = Exception("No valid connections")

		stubs["classes.host"].Host.getAll.return_value = [host_bad]
		mock_tracker = stubs["schedule_tracker"].updateScheduleTracker

		module.run()

		failure_calls = [c for c in mock_tracker.call_args_list
						 if c.kwargs.get("success") is False]
		assert failure_calls, "updateScheduleTracker(success=False) must be called when a host is unreachable"
		message = failure_calls[0].kwargs.get("message", "")
		assert "salvare.l42.eu" in message
		assert failure_calls[0].kwargs.get("job_name") == "prune-backups", \
			"updateScheduleTracker failure call must include job_name='prune-backups'"

	def test_good_hosts_success_after_one_bad(self):
		"""When one host is unreachable and others succeed with no prune errors,
		schedule-tracker still reports failure (the unreachable host counts)."""
		module, stubs = self._get_module_and_stubs()

		host_bad = MagicMock()
		host_bad.domain = "salvare.l42.eu"
		host_bad.getBackups.side_effect = Exception("No route to host")

		host_good = MagicMock()
		host_good.domain = "aurora.local"
		host_good.getBackups.return_value = []
		host_good.pruneStaleSnapshotPartials.return_value = 0

		stubs["classes.host"].Host.getAll.return_value = [host_bad, host_good]
		mock_tracker = stubs["schedule_tracker"].updateScheduleTracker

		module.run()

		# The run has a failure (bad host) so must emit success=False
		failure_calls = [c for c in mock_tracker.call_args_list
						 if c.kwargs.get("success") is False]
		assert failure_calls, "Unreachable host must cause a failure tracker call even if other hosts succeed"
		assert failure_calls[0].kwargs.get("job_name") == "prune-backups", \
			"updateScheduleTracker failure call must include job_name='prune-backups'"


# ---------------------------------------------------------------------------
# Recursive prune for snapshot (directory) backups (ADR-0002)
# ---------------------------------------------------------------------------

class TestRecursivePrune:
	"""Snapshot backups are directories, so prune() must use `rm -rf`, not `rm -f`."""

	def setup_method(self):
		sys.modules.pop("classes.backup", None)

	def _make_recursive_backup(self, host, instances):
		from classes.backup import Backup
		b = Backup(host, "avalon", "volume-snapshot", "lucos_photos_photos", recursive=True)
		for name, d, size, path in instances:
			b.addInstance(name, d, size, path)
		return b

	def test_recursive_prune_uses_rm_rf(self):
		from datetime import date, timedelta
		host = make_stored_host()
		# One fresh (kept), one old enough to prune (day 1, 28 days old → not kept)
		old_date = (date.today() - timedelta(days=28)).replace(day=1)
		fresh_date = date.today() - timedelta(days=1)
		b = self._make_recursive_backup(host, [
			("old", old_date, "—", "/share/backups/host/avalon/volume-snapshots/lucos_photos_photos/{}".format(old_date)),
			("fresh", fresh_date, "—", "/share/backups/host/avalon/volume-snapshots/lucos_photos_photos/{}".format(fresh_date)),
		])
		pruned = b.prune(dryrun=False)
		assert pruned == 1
		rm_cmd = host.connection.run.call_args[0][0]
		assert rm_cmd.startswith("rm -rf ")

	def test_recursive_dryrun_uses_ls_d(self):
		from datetime import date, timedelta
		host = make_stored_host()
		old_date = (date.today() - timedelta(days=28)).replace(day=1)
		fresh_date = date.today() - timedelta(days=1)
		b = self._make_recursive_backup(host, [
			("old", old_date, "—", "/snap/{}".format(old_date)),
			("fresh", fresh_date, "—", "/snap/{}".format(fresh_date)),
		])
		b.prune(dryrun=True)
		cmd = host.connection.run.call_args[0][0]
		assert "ls -d" in cmd
		assert "rm" not in cmd


# ---------------------------------------------------------------------------
# prune-backups.py script — stale partial GC
# ---------------------------------------------------------------------------

class TestPruneScriptPartialGC:
	"""prune-backups.py must call pruneStaleSnapshotPartials() on reachable hosts."""

	def _get_module_and_stubs(self):
		stubs = _stub_prune_modules()
		module = _import_prune_script(stubs)
		return module, stubs

	def test_prune_stale_partials_called_on_reachable_host(self):
		"""pruneStaleSnapshotPartials() is invoked on every host that responded to getBackups()."""
		module, stubs = self._get_module_and_stubs()

		host = MagicMock()
		host.domain = "aurora.local"
		host.getBackups.return_value = []
		host.pruneStaleSnapshotPartials.return_value = 0

		stubs["classes.host"].Host.getAll.return_value = [host]

		module.run()

		host.pruneStaleSnapshotPartials.assert_called_once()

	def test_prune_stale_partials_not_called_on_unreachable_host(self):
		"""If getBackups() raises (host unreachable), pruneStaleSnapshotPartials() is skipped."""
		module, stubs = self._get_module_and_stubs()

		host = MagicMock()
		host.domain = "salvare.l42.eu"
		host.getBackups.side_effect = Exception("No route to host")

		stubs["classes.host"].Host.getAll.return_value = [host]

		module.run()

		host.pruneStaleSnapshotPartials.assert_not_called()

	def test_prune_stale_partials_error_recorded_as_failure(self):
		"""If pruneStaleSnapshotPartials() raises, schedule-tracker reports failure with host domain."""
		module, stubs = self._get_module_and_stubs()

		host = MagicMock()
		host.domain = "aurora.local"
		host.getBackups.return_value = []
		host.pruneStaleSnapshotPartials.side_effect = Exception("permission denied")

		stubs["classes.host"].Host.getAll.return_value = [host]
		mock_tracker = stubs["schedule_tracker"].updateScheduleTracker

		module.run()

		failure_calls = [c for c in mock_tracker.call_args_list
						 if c.kwargs.get("success") is False]
		assert failure_calls, "Partial prune error must cause a failure tracker call"
		message = failure_calls[0].kwargs.get("message", "")
		assert "aurora.local" in message


# ---------------------------------------------------------------------------
# backup_max_count — per-host cap applied on top of toKeep()
# ---------------------------------------------------------------------------

class TestBackupMaxCount:

	def setup_method(self):
		sys.modules.pop("classes.backup", None)

	def _prune(self, max_count, ages, type="volume", schedule_keeps=lambda age: True):
		"""Prune a backup with one instance per age (in days); return the ages deleted."""
		from classes.backup import Backup
		host = make_stored_host()
		host.backup_max_count = max_count
		b = Backup(host, "source_host", type, "test_backup")
		for age in ages:
			b.addInstance(str(age), date.today() - timedelta(days=age), "10M", "/backups/age-{}".format(age))
		b.toKeep = lambda i: schedule_keeps((date.today() - i["date"]).days)
		count = b.prune(dryrun=False)
		deleted = sorted(int(c[0][0].rsplit("-", 1)[1]) for c in host.connection.run.call_args_list)
		assert count == len(deleted)
		return deleted

	def test_schedule_keeps_more_than_cap_drops_oldest(self):
		assert self._prune(3, [5, 0, 3, 1, 4, 2]) == [3, 4, 5]

	def test_schedule_keeps_exactly_cap(self):
		assert self._prune(3, [0, 1, 2]) == []

	def test_schedule_keeps_fewer_than_cap_nothing_extra_kept(self):
		assert self._prune(3, range(6), schedule_keeps=lambda age: age < 2) == [2, 3, 4, 5]

	def test_cap_counts_only_instances_the_schedule_keeps(self):
		assert self._prune(3, range(8), schedule_keeps=lambda age: age % 2 == 0) == [1, 3, 5, 6, 7]

	def test_stopped_source_keeps_newest_copy_when_schedule_rejects_all(self):
		assert self._prune(3, [10, 9, 8], schedule_keeps=lambda age: False) == [9, 10]

	@pytest.mark.parametrize("max_count", [None, 0, -1, "3", True])
	def test_no_cap_without_a_positive_integer(self, max_count):
		assert self._prune(max_count, range(6)) == []

	@pytest.mark.parametrize("type", ["volume", "repository", "volume-snapshot"])
	def test_dated_types_are_capped(self, type):
		assert self._prune(3, range(5), type=type) == [3, 4]

	def test_one_off_is_never_capped(self):
		assert self._prune(3, range(6), type="one-off") == []

	@pytest.mark.parametrize("config, expected", [
		({}, None),
		({"backup_max_count": None}, None),
		({"backup_max_count": 3}, 3),
	])
	def test_host_reads_field_from_config(self, config, expected):
		stubs = {name: MagicMock() for name in ["fabric", "invoke", "utils.config", "classes.volume", "classes.oneoff", "classes.shell"]}
		stubs["utils.config"].getHostsConfig.return_value = {"somehost": {"domain": "somehost.example", **config}}
		with patch.dict("sys.modules", stubs):
			sys.modules.pop("classes.host", None)
			from classes.host import Host
			assert Host("somehost").backup_max_count == expected
