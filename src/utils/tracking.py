import datetime
import threading
from classes.host import Host
from classes.volume import Volume
from classes.repository import Repository
from schedule_tracker import updateScheduleTracker
from utils.config import getVolumesConfig

RETRY_DELAY_SECONDS = 5 * 60  # Retry after 5 minutes if any host fails tracking
_retry_timer = None
latestInfo = None  # Populated by fetchAllInfo(); None until the first run completes
_tracking_lock = threading.Lock()


class TrackingNotReadyError(Exception):
	"""Raised by getAllInfo() when the first tracking run hasn't completed yet."""
	pass

def format_backup_without_original(bwo_key, all_backups):
	"""Format one backups-without-original entry with storage-host coverage.

	bwo_key: a string like "avalon/lucos_contacts_staticfiles"
	all_backups: list of backup dicts (each has source_host, name, stored_host, type)

	Returns a string like:
	  "avalon/lucos_contacts_staticfiles (copies on: aurora, salvare, xwing)"
	"""
	stored_hosts = sorted({
		b["stored_host"]
		for b in all_backups
		if b["type"] in ("volume", "one-off") and "stored_host" in b
		and "{}/{}".format(b["source_host"], b["name"]) == bwo_key
	})
	return "{} (copies on: {})".format(bwo_key, ", ".join(stored_hosts))

def logProblems(info):
	"""/_info is public and only gives counts, so the names go to the logs."""
	for label, items in (
		("Volumes missing from lucos_configy", info["notInConfig"]),
		("Volumes not found on host", info["notOnHost"]),
		("Backups without originals", [format_backup_without_original(bwo, info["backups"]) for bwo in info["backupsWithoutOriginals"]]),
		("Hosts which failed tracking", ["{}: {}".format(host.domain, err) for host, err in info["hostsFailedTracking"].items()]),
	):
		if items:
			print("\033[93m{}: {}\033[0m".format(label, ", ".join(items)), flush=True)

def fetchAllInfo():
	"""Runs one tracking pass.  Returns False, doing nothing, if one is already running."""
	if not _tracking_lock.acquire(blocking=False):
		print("Tracking already in progress — skipping", flush=True)
		return False
	try:
		_runTracking()
		return True
	finally:
		_tracking_lock.release()

def _runTracking():
	global _retry_timer
	# Cancel any pending retry — we're doing a fresh run now
	if _retry_timer is not None:
		_retry_timer.cancel()
		_retry_timer = None
	print ("\033[0mTracking Backups...", flush=True)
	try:
		info = {
			"hosts": {},
			"volumes": [],
			"one_off_files": [],
			"notInConfig": [],
			"notOnHost": [],
			"backups": [],
			"repositories": [],
			"hostsFailedTracking": {}
		}
		for host in Host.getAll():
			try:
				info["hosts"][host.name] = host.getData()
				info["volumes"] += info["hosts"][host.name]["volumes"]
				info["one_off_files"] += info["hosts"][host.name]["one_off_files"]
				info["backups"] += info["hosts"][host.name]["backups"]
			except Exception as error:
				info["hostsFailedTracking"][host] = str(error)
			finally:
				host.closeConnection()
		info["repositories"] = [repo.getData() for repo in Repository.getAll()]
		for volume in info["volumes"]:
			if not volume["known"]:
				info["notInConfig"].append(volume["name"])
			volume["backups"] = []
			for backup in info["backups"]:
				# "volume-snapshot" is the incremental (rsync --link-dest) backup
				# type; match it to its volume too so an incremental-strategy volume
				# doesn't render as "No Backups".
				if backup['type'] in ("volume", "volume-snapshot") and volume["name"] == backup["name"] and volume["source_host"] == backup["source_host"]:
					volume["backups"].append(backup)
		for file in info["one_off_files"]:
			file["backups"] = []
			for backup in info["backups"]:
				if backup['type'] == "one-off" and file["name"] == backup["name"] and file["source_host"] == backup["source_host"]:
					file["backups"].append(backup)
		for repo in info["repositories"]:
			repo["backups"] = []
			for backup in info["backups"]:
				if backup['type'] == "repository" and repo["name"] == backup["name"]:
					repo["backups"].append(backup)

		info["notOnHost"] = Volume.getMissing(info["volumes"])

		# Find backups for volumes that no longer exist on their source host.
		# This could indicate accidental deletion, a failed restore, or a volume
		# removed without cleaning up its backups.
		# Hosts that failed tracking are excluded — their volume state is unknown.
		failed_host_names = {host.name for host in info["hostsFailedTracking"]}
		live_volume_keys = {(v["source_host"], v["name"]) for v in info["volumes"]}
		seen_backup_volume_keys = set()
		backups_without_originals = []
		for backup in info["backups"]:
			if backup["type"] not in ("volume", "volume-snapshot"):
				continue
			key = (backup["source_host"], backup["name"])
			if key in seen_backup_volume_keys:
				continue
			seen_backup_volume_keys.add(key)
			if backup["source_host"] in failed_host_names:
				continue
			if key not in live_volume_keys and backup["name"] in getVolumesConfig():
				# Only flag if the volume is still declared in configy.
				# A volume absent from BOTH the host AND configy is an intentional
				# decommission (archival checklist step 2a) whose backups we
				# deliberately retain — see lucos/docs/repo-archival.md line 143.
				backups_without_originals.append("{}/{}".format(backup["source_host"], backup["name"]))
		live_one_off_keys = {(f["source_host"], f["name"]) for f in info["one_off_files"]}
		seen_backup_one_off_keys = set()
		for backup in info["backups"]:
			if backup["type"] != "one-off":
				continue
			key = (backup["source_host"], backup["name"])
			if key in seen_backup_one_off_keys:
				continue
			seen_backup_one_off_keys.add(key)
			if backup["source_host"] in failed_host_names:
				continue
			if key not in live_one_off_keys:
				backups_without_originals.append("{}/{}".format(backup["source_host"], backup["name"]))
		info["backupsWithoutOriginals"] = backups_without_originals

		info["update_time"] = datetime.datetime.now(datetime.timezone.utc)

		# Only updates the global variable once all info is fetched
		global latestInfo
		latestInfo = info
		logProblems(info)

		updateScheduleTracker(
			success=True,
			job_name="tracking",
			frequency=60*60, # 1 hour in seconds
		)
		print("\033[92m" + "Tracking completed successfully" + "\033[0m", flush=True)
		# If any hosts failed, schedule an automatic retry so the service self-heals
		# without waiting for the next hourly cron run
		if info["hostsFailedTracking"]:
			_retry_timer = threading.Timer(RETRY_DELAY_SECONDS, fetchAllInfo)
			_retry_timer.daemon = True
			_retry_timer.start()
			print("\033[93mRetrying tracking in {} minutes due to {} host(s) failing\033[0m".format(
				RETRY_DELAY_SECONDS // 60,
				len(info["hostsFailedTracking"]),
			), flush=True)
	except Exception as error:
		print ("\033[91m** Error ** " + str(error) + "\033[0m", flush=True)
		updateScheduleTracker(
			success=False,
			job_name="tracking",
			message=str(error),
			frequency=60*60, # 1 hour in seconds
		)
		raise error

def getAllInfo():
	if latestInfo is None:
		raise TrackingNotReadyError("Startup in progress — backup data is being fetched")
	return latestInfo

# Start the first tracking run in a background thread so the HTTP server can
# start immediately and answer healthchecks while data is being fetched.
_initial_thread = threading.Thread(target=fetchAllInfo, daemon=True)
_initial_thread.start()