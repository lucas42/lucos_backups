import threading
import yaml, requests
from schedule_tracker import updateScheduleTracker

inactive_host_list = ['virgon-express'] # Not currently online.  TODO: handle offline hosts more gracefully
config = {}
_config_lock = threading.Lock()

def getVolumesConfig():
	return config["volumes"]

def getHostsConfig():
	active_hosts = {}
	for host in config["hosts"]:
		if host not in inactive_host_list:
			active_hosts[host] = config["hosts"][host]
	return active_hosts

def getAllDomains(ignore_host):
	domainlist = []
	for hostname in config["hosts"]:
		target_domain = config["hosts"][hostname]["domain"]
		if hostname not in inactive_host_list and target_domain != ignore_host.domain:
			domainlist.append(target_domain)
	return domainlist

def fetchConfig():
	"""Fetches config from configy.  Returns False, doing nothing, if a fetch is already running."""
	if not _config_lock.acquire(blocking=False):
		print("Config fetch already in progress — skipping", flush=True)
		return False
	try:
		_runConfigFetch()
		return True
	finally:
		_config_lock.release()

def _runConfigFetch():
	print ("\033[0mFetching config...", flush=True)
	try:

		volume_resp = requests.get("https://configy.l42.eu/volumes", headers={
			"Accept": "application/x-yaml",
			"User-Agent": "lucos_backups",
		}, timeout=30)
		volume_resp.raise_for_status()
		volume_yaml = volume_resp.content.decode("utf-8")
		config["volumes"] = {}
		for volume in yaml.safe_load(volume_yaml):
			config["volumes"][volume['id']] = volume

		host_resp = requests.get("https://configy.l42.eu/hosts", headers={
			"Accept": "application/x-yaml",
			"User-Agent": "lucos_backups",
		}, timeout=30)
		host_resp.raise_for_status()
		host_yaml = host_resp.content.decode("utf-8")
		config["hosts"] = {}
		for host in yaml.safe_load(host_yaml):
			config["hosts"][host['id']] = host

		with open('config.yaml', 'w') as config_file:
			yaml.dump(config, config_file, default_flow_style=False)
		updateScheduleTracker(
			success=True,
			job_name="config",
			frequency=60*60, # 1 hour in seconds
		)
		print("\033[92m" + "Config fetched successfully" + "\033[0m", flush=True)
	except Exception as error:
		print ("\033[91m** Error ** " + str(error) + "\033[0m", flush=True)
		updateScheduleTracker(
			success=False,
			job_name="config",
			message=str(error),
			frequency=60*60, # 1 hour in seconds
		)
		raise error

try:
	with open('config.yaml', 'r') as config_file:
		read_config = yaml.safe_load(config_file)
	if read_config:
		config = read_config
	else:
		fetchConfig()
except FileNotFoundError:
	fetchConfig()
