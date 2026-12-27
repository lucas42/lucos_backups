"""
Unit tests for the pause-during-backup path (#344):
- Volume reads `pause_during_backup` from config (default off)
- a paused archive seeds a local mirror unpaused, pauses writers only while
  bringing it up to date, then compresses unpaused and keeps the mirror
- there is no fallback to a live tar when the capture fails
- pause_during_backup + incremental is refused at backup time

Tests run from src/ so that effort_labels.yaml is accessible at module load.
"""
import json
import shlex
import sys
import pytest
from unittest.mock import MagicMock, patch
from invoke import Result
from invoke.exceptions import UnexpectedExit


FAKE_VOLUMES_CONFIG = {
	"lucos_aithne_credential_store": {
		"description": "Auth store",
		"recreate_effort": "considerable",
		"pause_during_backup": True,
	},
	"lucos_notes_data": {
		"description": "Notes data",
		"recreate_effort": "small",
	},
	"lucos_bad_combo": {
		"description": "Misconfigured",
		"recreate_effort": "small",
		"backup_strategy": "incremental",
		"pause_during_backup": True,
	},
}

FAKE_HOSTS_CONFIG = {
	"avalon": {"domain": "avalon.l42.eu", "backup_root": "/srv/backups/"},
}


def make_raw_json(name):
	return json.dumps({
		"Name": name,
		"Mountpoint": "/var/lib/docker/volumes/{}/_data".format(name),
		"Labels": "com.docker.compose.project=lucos_aithne",
	})


def run_result(stdout=""):
	result = MagicMock()
	result.stdout = stdout
	return result


class TestPauseDuringBackup:

	def setup_method(self):
		fake_config = MagicMock()
		fake_config.getVolumesConfig = MagicMock(return_value=FAKE_VOLUMES_CONFIG)
		fake_config.getHostsConfig = MagicMock(return_value=FAKE_HOSTS_CONFIG)
		sys.modules.setdefault("utils", MagicMock())
		sys.modules["utils.config"] = fake_config

		import importlib
		import classes.volume
		importlib.reload(classes.volume)

		self.vol_patcher = patch("classes.volume.getVolumesConfig", return_value=FAKE_VOLUMES_CONFIG)
		self.hosts_patcher = patch("classes.volume.getHostsConfig", return_value=FAKE_HOSTS_CONFIG)
		self.vol_patcher.start()
		self.hosts_patcher.start()

		from classes.volume import Volume
		self.Volume = Volume

	def teardown_method(self):
		self.vol_patcher.stop()
		self.hosts_patcher.stop()
		sys.modules.pop("utils.config", None)

	def _make_volume(self, name="lucos_aithne_credential_store", writers="lucos_aithne\n"):
		host = MagicMock()
		host.name = "avalon"
		host.domain = "avalon.l42.eu"
		host.backup_root = "/srv/backups/"
		host.connection = MagicMock()

		def run(command, **kwargs):
			if command.startswith("docker ps --filter volume="):
				return run_result(writers)
			return run_result("Paused for 12ms: lucos_aithne")
		host.connection.run.side_effect = run
		return self.Volume(host, make_raw_json(name))

	def _commands(self, vol):
		return [c[0][0] for c in vol.host.connection.run.call_args_list]

	def test_pause_during_backup_read_from_config(self):
		vol = self._make_volume()
		assert vol.pause_during_backup is True
		assert vol.data["pause_during_backup"] is True

	def test_pause_during_backup_defaults_off(self):
		vol = self._make_volume("lucos_notes_data")
		assert vol.pause_during_backup is False
		assert vol.data["pause_during_backup"] is False

	def test_unknown_volume_is_not_paused(self):
		vol = self._make_volume("lucos_not_in_config")
		assert vol.pause_during_backup is False

	def test_unpaused_volume_keeps_the_plain_live_tar(self):
		vol = self._make_volume("lucos_notes_data")
		vol.archiveLocally()
		commands = self._commands(vol)
		assert not any("docker ps --filter" in c for c in commands)
		assert any("tar -C /raw-data -czf" in c for c in commands)

	def _captures(self, vol):
		# argv of each capture: sh -c <script> <$0> <timeout> <watchdog> <image> <volume> <mount> <mirror> <writers...>
		return [shlex.split(c) for c in self._commands(vol) if c.startswith("sh -c ")]

	def test_paused_archive_seeds_unpaused_then_pauses_the_discovered_writers(self):
		vol = self._make_volume(writers="lucos_aithne\nlucos_aithne_sidecar\n")
		(archive_path, date) = vol.archiveLocally()

		seed, paused = self._captures(vol)
		assert "docker pause" in paused[2]
		volume_args = ["lucos_aithne_credential_store", "/srv/backups/local", "/srv/backups/local/.staging/lucos_aithne_credential_store"]
		assert seed[7:] == volume_args
		assert paused[7:] == volume_args + ["lucos_aithne", "lucos_aithne_sidecar"]
		assert seed[4] == "600"
		assert paused[4] == "180"
		assert paused[6].startswith("lucas42/lucos_backups:")
		assert archive_path == "/srv/backups/local/volume/lucos_aithne_credential_store.{}.tar.gz".format(date)

	def _fail_first_capture(self, vol, exited):
		original = vol.host.connection.run.side_effect
		failures = [UnexpectedExit(Result(exited=exited))]

		def run(command, **kwargs):
			if command.startswith("sh -c ") and failures:
				raise failures.pop()
			return original(command, **kwargs)
		vol.host.connection.run.side_effect = run

	def test_files_vanishing_during_the_seed_pass_is_tolerated(self):
		vol = self._make_volume()
		self._fail_first_capture(vol, 24)
		vol.archiveLocally()
		assert any("-czf" in c for c in self._commands(vol))

	def test_seed_pass_failure_fails_without_pausing(self):
		vol = self._make_volume()
		self._fail_first_capture(vol, 23)
		with pytest.raises(UnexpectedExit):
			vol.archiveLocally()
		assert self._commands(vol)[-1].startswith("sh -c ")

	def test_compression_reads_the_mirror_after_capture_and_renames_into_place(self):
		vol = self._make_volume()
		(archive_path, _) = vol.archiveLocally()
		commands = self._commands(vol)
		last_capture = max(i for i, c in enumerate(commands) if c.startswith("sh -c "))
		tar_index = next(i for i, c in enumerate(commands) if "-czf" in c)
		assert tar_index > last_capture
		assert "/raw-data" not in commands[tar_index]
		assert 'mv "$1" "$2"' in commands[tar_index]
		assert commands[tar_index].endswith(archive_path)

	def test_only_the_partial_archive_is_removed_not_the_mirror(self):
		vol = self._make_volume()
		vol.archiveLocally()
		removals = [c for c in self._commands(vol) if " rm " in c]
		assert len(removals) == 1
		assert removals[0].endswith("rm -f /srv/backups/local/.staging/lucos_aithne_credential_store.tar.gz")

	def test_capture_failure_raises_cleans_up_and_does_not_compress(self):
		vol = self._make_volume()
		original = vol.host.connection.run.side_effect

		def run(command, **kwargs):
			if command.startswith("sh -c "):
				raise RuntimeError("capture exited 124")
			return original(command, **kwargs)
		vol.host.connection.run.side_effect = run

		with pytest.raises(RuntimeError, match="capture exited 124"):
			vol.archiveLocally()
		commands = self._commands(vol)
		assert not any("-czf" in c for c in commands)

	def test_cleanup_failure_does_not_mask_the_compression_error(self):
		vol = self._make_volume()
		original = vol.host.connection.run.side_effect

		def run(command, **kwargs):
			if "-czf" in command:
				raise RuntimeError("disk full")
			if "rm -f" in command:
				raise RuntimeError("host went away")
			return original(command, **kwargs)
		vol.host.connection.run.side_effect = run

		with pytest.raises(RuntimeError, match="disk full"):
			vol.archiveLocally()

	def test_capture_is_bounded_below_the_watchdog(self):
		import classes.volume as volume_module
		vol = self._make_volume()
		vol.archiveLocally()
		capture_call = [c for c in vol.host.connection.run.call_args_list if c[0][0].startswith("sh -c ")][-1]
		assert capture_call[1]["timeout"] < volume_module.PAUSED_WATCHDOG_SECONDS
		assert volume_module.PAUSED_CAPTURE_TIMEOUT < volume_module.PAUSED_WATCHDOG_SECONDS

	def test_no_writers_takes_a_single_unpaused_pass(self):
		vol = self._make_volume(writers="")
		vol.archiveLocally()
		(only,) = self._captures(vol)
		assert only[-1].endswith(".staging/lucos_aithne_credential_store")

	def test_pause_during_backup_with_incremental_is_refused(self):
		vol = self._make_volume("lucos_bad_combo")
		vol.backupIncremental = MagicMock()
		with pytest.raises(Exception, match="pause_during_backup"):
			vol.backup()
		vol.backupIncremental.assert_not_called()
