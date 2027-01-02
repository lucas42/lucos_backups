'''
Volume
A particular docker volume stored on given `Host`
'''
import yaml
import json
import os
import shlex
from invoke.exceptions import UnexpectedExit
from datetime import datetime
from utils.config import getVolumesConfig, getHostsConfig

with open("effort_labels.yaml") as effort_labels_yaml:
	effort_labels = yaml.safe_load(effort_labels_yaml)

# Runs on the source host to pause a volume's writers around a fast local read.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "paused-capture.sh")) as paused_capture_script_file:
	PAUSED_CAPTURE_SCRIPT = paused_capture_script_file.read()

# Upper bound on the paused read; exceeding it unpauses and fails the backup.
PAUSED_CAPTURE_TIMEOUT = 180
# Independent backstop that unpauses even if the capture script is killed outright.
PAUSED_WATCHDOG_SECONDS = 240
# Upper bound on the unpaused pass which seeds the mirror.
SEED_CAPTURE_TIMEOUT = 600
# rsync's exit status for "some source files vanished before they could be transferred".
RSYNC_FILES_VANISHED = 24

class Volume:
	def __init__(self, host, rawjson):
		self.host = host
		data = json.loads(rawjson)
		self.name = data["Name"]
		self.path = data["Mountpoint"]
		if self.name in getVolumesConfig():
			known = True
			description = getVolumesConfig()[self.name]["description"]
			effort_id = getVolumesConfig()[self.name]["recreate_effort"]
			skip_backup = getVolumesConfig()[self.name].get("skip_backup", False)
			skip_backup_on_hosts = getVolumesConfig()[self.name].get("skip_backup_on_hosts", [])
			# Absent / null / "full-snapshot" → the default daily full tar+scp.
			# "incremental" → rsync --link-dest hardlink-rotated snapshots (ADR-0002).
			backup_strategy = getVolumesConfig()[self.name].get("backup_strategy") or "full-snapshot"
			# Pause the volume's running writers during the local read (#344).
			pause_during_backup = getVolumesConfig()[self.name].get("pause_during_backup") or False
		else:
			known = False
			description = "Unknown Volume"
			effort_id = "unknown"
			skip_backup = False
			skip_backup_on_hosts = []
			backup_strategy = "full-snapshot"
			pause_during_backup = False
		self.backup_strategy = backup_strategy
		self.pause_during_backup = pause_during_backup
		labels = {}
		if data["Labels"]:
			for label in data["Labels"].split(","):
				key, value = label.split("=", 1)
				labels[key] = value
		if 'com.docker.compose.project' not in labels:
			raise Exception("No Docker Compose project label on volume "+self.name)
		project = labels['com.docker.compose.project']

		if effort_id not in effort_labels:
			print("\033[93m** Warn ** Unknown recreate_effort '{}' for volume {} — falling back to 'unknown'\033[0m".format(effort_id, self.name), flush=True)
			effort_id = "unknown"
		self.effort = {
			'id': effort_id,
			'label': effort_labels[effort_id],
		}
		self.data = {
			'name': self.name,
			'description': description,
			'known': known,
			'effort': self.effort,
			'skip_backup': skip_backup,
			'skip_backup_on_hosts': skip_backup_on_hosts,
			'backup_strategy': backup_strategy,
			'pause_during_backup': pause_during_backup,
			'project': {
				'name': project,
				'link': "https://github.com/lucas42/"+project,
			},
			'source_host': self.host.name
		}

	def __str__(self):
		return "<Volume {} on {}>".format(self.name, self.host.name)

	# Creates a compressed tarball of the volume and saves it on the local drive
	# NB: will replace any existing tarball for a volume of the same name
	def archiveLocally(self):
		print("Creating local archive of "+str(self), flush=True)
		archiveDirectory = self.host.backup_root + "local/volume"
		date = datetime.today().strftime('%Y-%m-%d')
		archivePath = "{archive_directory}/{volume_name}.{date}.tar.gz".format(archive_directory=archiveDirectory, volume_name=self.name, date=date)
		self.host.connection.run("mkdir -p {}".format(archiveDirectory), timeout=3)
		if self.pause_during_backup:
			self.archiveWithWritersPaused(archivePath)
			return (archivePath, date)
		self.host.connection.run("docker run --rm --volume {volume_name}:/raw-data --mount src={archive_directory},target={archive_directory},type=bind alpine:latest tar -C /raw-data -czf {archive_path} .".format(
			volume_name=self.name,
			archive_directory=archiveDirectory,
			archive_path=archivePath,
		), timeout=600)
		return (archivePath, date)

	# The running containers that mount this volume, i.e. its potential writers.
	def findWriters(self):
		result = self.host.connection.run(
			"docker ps --filter volume={} --format '{{{{.Names}}}}'".format(shlex.quote(self.name)),
			hide=True, timeout=10,
		)
		return [name.strip() for name in result.stdout.splitlines() if name.strip()]

	# Rsyncs the volume into its local mirror, pausing the given writers meanwhile.
	def captureToMirror(self, localRoot, mirrorPath, timeout, writers):
		# Local import to avoid circular dependency (host.py imports volume.py)
		from classes.host import backup_image_ref
		command = " ".join(shlex.quote(arg) for arg in [
			"sh", "-c", PAUSED_CAPTURE_SCRIPT, "paused-capture",
			str(timeout), str(PAUSED_WATCHDOG_SECONDS), backup_image_ref(),
			self.name, localRoot, mirrorPath,
		] + writers)
		result = self.host.connection.run(command, hide=True, timeout=timeout + 30)
		print(result.stdout.strip(), flush=True)

	# Like the plain archive, but the volume's writers are paused for the read, so
	# the archive is one point in time rather than a smear across live writes.
	# A persistent mirror is brought up to date unpaused, so only the changes since
	# then are copied while paused; compression runs after.
	# Any failure raises: there is deliberately no fallback to a live tar.
	def archiveWithWritersPaused(self, archivePath):
		localRoot = self.host.backup_root + "local"
		# Dot-prefixed so neither find_backup_files walker lists them as backups.
		# The mirror is kept between runs; the partial archive isn't.
		mirrorPath = "{}/.staging/{}".format(localRoot, self.name)
		partialPath = "{}/.staging/{}.tar.gz".format(localRoot, self.name)
		self.host.connection.run("mkdir -p {}".format(mirrorPath), timeout=3)
		writers = self.findWriters()
		if writers:
			try:
				self.captureToMirror(localRoot, mirrorPath, SEED_CAPTURE_TIMEOUT, [])
			except UnexpectedExit as error:
				# Expected from a live volume; the paused pass makes the mirror exact.
				if error.result.exited != RSYNC_FILES_VANISHED:
					raise
		# With no writers the volume is at rest, so this one pass is the whole capture.
		self.captureToMirror(localRoot, mirrorPath, PAUSED_CAPTURE_TIMEOUT if writers else SEED_CAPTURE_TIMEOUT, writers)
		try:
			# Rename into place, so an interrupted compression never leaves a partial
			# archive where tracking would count it.
			self.host.connection.run("docker run --rm --mount src={root},target={root},type=bind alpine:latest sh -c {script}".format(
				root=localRoot,
				script=shlex.quote('tar -C "$0" -czf "$1" . && mv "$1" "$2"') + " " + " ".join(shlex.quote(path) for path in (mirrorPath, partialPath, archivePath)),
			), timeout=600)
		finally:
			try:
				self.host.connection.run("docker run --rm --mount src={root},target={root},type=bind alpine:latest rm -f {partial}".format(
					root=localRoot,
					partial=partialPath,
				), hide=True, timeout=60)
			except Exception as error:
				print("\033[93m** Warn ** Couldn't remove partial archive {}: {}\033[0m".format(partialPath, error), flush=True)

	# Backs up the volume to all available hosts (except the one the volume is on)
	def backupToAll(self):
		# Local import to avoid circular dependency (host.py imports volume.py)
		from classes.host import Host
		(archive_path, date) = self.archiveLocally()
		failures = []
		for hostname in getHostsConfig():
			if hostname in self.data["skip_backup_on_hosts"]:
				print("Skipping {} (in skip_backup_on_hosts list) for {}".format(hostname, self.name), flush=True)
				continue
			target_host = Host(hostname)
			if target_host.domain != self.host.domain:
				try:
					target_path = target_host.backup_root + "host/{}/volume/".format(self.host.name)
					self.host.copyFileTo(archive_path, target_host, target_path)
				except Exception as e:
					print("Failed to copy {} to {}: {}".format(self.name, hostname, e), flush=True)
					failures.append((hostname, e))
		if failures:
			failed_hosts = ", ".join(h for h, _ in failures)
			raise Exception("backupToAll failed for {} host(s): {}".format(len(failures), failed_hosts))

	# Backs up the volume to all available hosts as an incremental, hardlink-rotated
	# rsync snapshot (ADR-0002).  Unlike backupToAll() there is no local tarball step:
	# rsync transfers directly from the live volume to each destination's dated
	# snapshot directory.
	def backupIncremental(self):
		# Local import to avoid circular dependency (host.py imports volume.py)
		from classes.host import Host
		date = datetime.today().strftime('%Y-%m-%d')
		failures = []
		for hostname in getHostsConfig():
			if hostname in self.data["skip_backup_on_hosts"]:
				print("Skipping {} (in skip_backup_on_hosts list) for {}".format(hostname, self.name), flush=True)
				continue
			target_host = Host(hostname)
			if target_host.domain != self.host.domain:
				try:
					self.host.rsyncVolumeSnapshot(self.name, target_host, date)
				except Exception as e:
					print("Failed to rsync {} to {}: {}".format(self.name, hostname, e), flush=True)
					failures.append((hostname, e))
		if failures:
			failed_hosts = ", ".join(h for h, _ in failures)
			raise Exception("backupIncremental failed for {} host(s): {}".format(len(failures), failed_hosts))

	def shouldBackup(self):
		if self.data["skip_backup"]:
			return False
		return True

	def backup(self):
		if not self.shouldBackup():
			return 0
		if self.backup_strategy == "incremental":
			# Pausing would freeze the writers for the whole WAN rsync (#344).
			if self.pause_during_backup:
				raise Exception("{} sets pause_during_backup with backup_strategy incremental, which is not supported — refusing to back it up".format(self.name))
			self.backupIncremental()
		else:
			self.backupToAll()
		return 1

	def getData(self):
		return self.data

	@classmethod
	def getMissing(cls, volumes):
		missingVolumes = []
		for volumeName in getVolumesConfig():
			if not Volume.inList(volumeName, volumes):
				missingVolumes.append(volumeName)
				print("\033[93m** Warn ** Volume {} is in lucos_configy but not found on any host\033[0m".format(volumeName), flush=True)
		return missingVolumes

	@classmethod
	def inList(cls, volumeName, allVolumes):
		for volume in allVolumes:
			if volumeName == volume["name"]:
				return True
		return False