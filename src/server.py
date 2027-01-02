#! /usr/local/bin/python3
import json, sys, os, traceback, html, datetime, zoneinfo, urllib, ipaddress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
import threading
from utils.tracking import getAllInfo, fetchAllInfo, TrackingNotReadyError
from jinja2 import Environment, FileSystemLoader, select_autoescape
from utils.auth import checkAuth, authenticate, AuthException, ForbiddenException
from utils.config import fetchConfig
if not os.environ.get("PORT"):
	sys.exit("\033[91mPORT not set\033[0m")
try:
	port = int(os.environ.get("PORT"))
except ValueError:
	sys.exit("\033[91mPORT isn't an integer\033[0m")

def toLondonTime(value):
	return value.astimezone(zoneinfo.ZoneInfo("Europe/London")).strftime('%H:%M %Y-%m-%d')
def breakUnderscores(value):
	return value.replace("_", "​_​")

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
		if b["type"] in ("volume", "one-off")
		and "{}/{}".format(b["source_host"], b["name"]) == bwo_key
	})
	return "{} (copies on: {})".format(bwo_key, ", ".join(stored_hosts))

MIN_REFRESH_INTERVAL_SECONDS = 60  # Minimum seconds between refreshes (prevents SSH fan-out spam)
_last_config_refresh = None  # Updated after each successful /refresh-config POST
_tracking_lock = threading.Lock()
_config_lock = threading.Lock()

templateEnv = Environment(loader=FileSystemLoader("templates/"), autoescape=select_autoescape())
templateEnv.filters["london_time"] = toLondonTime
templateEnv.filters["break_underscores"] = breakUnderscores

class BackupsHandler(BaseHTTPRequestHandler):
	def do_GET(self):
		self.method = "GET"
		self.frontController()
	def do_POST(self):
		self.method = "POST"
		self.frontController()
	def frontController(self):
		try:
			self.parsed = urllib.parse.urlparse(self.path)
			self.parsed_query = dict(urllib.parse.parse_qsl(self.parsed.query))
			cookies = SimpleCookie()
			cookies.load(self.headers.get('Cookie', ''))
			self.cookies = {k: v.value for k, v in cookies.items()}
			if (self.parsed.path == "/" or self.parsed.path == "/hosts" or self.parsed.path == "/hosts/"):
				self.summaryController()
			elif (self.parsed.path.startswith("/hosts/")):
				self.hostController()
			elif (self.parsed.path == "/lucos_navbar.js"):
				self.staticFileController("lucos_navbar.js", "text/javascript")
			elif (self.parsed.path == "/style.css"):
				self.staticFileController("style.css", "text/css")
			elif (self.parsed.path == "/icon.png"):
				self.staticFileController("icon.png", "image/png")
			elif (self.parsed.path == "/maskable_icon.png"):
				self.staticFileController("maskable_icon.png", "image/png")
			elif (self.parsed.path == "/manifest.json"):
				self.staticFileController("manifest.json", "application/manifest+json")
			elif (self.parsed.path == "/_info"):
				self.infoController()
			elif (self.parsed.path == "/refresh-tracking"):
				self.refreshTrackingController()
			elif (self.parsed.path == "/refresh-config"):
				self.refreshConfigController()
			else:
				self.send_error(404, "Page Not Found")
		except AuthException:
			authenticate(self)
		except ForbiddenException as forbidden:
			aithne_origin = os.environ.get("AITHNE_ORIGIN", "https://aithne.l42.eu")
			output = templateEnv.get_template("403.html.jinja").render({
				'required_scope': forbidden.required_scope,
				'AITHNE_ORIGIN': aithne_origin,
			})
			self.send_response(403)
			self.send_header("Content-type", "text/html")
			self.end_headers()
			self.wfile.write(bytes(output, "utf-8"))
		except TrackingNotReadyError:
			aithne_origin = os.environ.get("AITHNE_ORIGIN", "https://aithne.l42.eu")
			output = templateEnv.get_template("startup.html.jinja").render({'AITHNE_ORIGIN': aithne_origin})
			self.send_response(503)
			self.send_header("Content-type", "text/html")
			self.end_headers()
			self.wfile.write(bytes(output, "utf-8"))
		self.wfile.flush()
		self.connection.close()
	def checkRefreshAuth(self):
		# The cron jobs run inside this container; anything via the published port has a non-loopback address
		if not ipaddress.ip_address(self.client_address[0]).is_loopback:
			checkAuth(self)
	def infoController(self):
		try:
			data = getAllInfo()
		except TrackingNotReadyError:
			self.send_response(200)
			self.send_header("Content-type", "application/json")
			self.end_headers()
			self.wfile.write(bytes(json.dumps({
				"system": "lucos_backups",
				"title": "Backups",
				"ci": {"circle": "gh/lucas42/lucos_backups"},
				"checks": {
					"startup": {
						"ok": False,
						"techDetail": "Whether backup tracking data has been loaded",
						"debug": "startup in progress — data is being fetched",
					},
				},
				"metrics": {},
			}, indent="\t")+"\n\n", "utf-8"))
			return
		data_age = datetime.datetime.now(datetime.timezone.utc) - data["update_time"]
		output = {
			"system": "lucos_backups",
			"title": "Backups",
			"ci": {
				"circle": "gh/lucas42/lucos_backups",
			},
			"checks": {
				"volume-config": {
					"techDetail": "Whether any docker volumes found on hosts aren't in lucos_configy",
					"ok": (len(data["notInConfig"]) == 0),
					"debug": "Volumes missing from lucos_configy: "+", ".join(data["notInConfig"]),
					"dependsOn": "lucos_configy",
				},
				"volume-host": {
					"techDetail": "Whether any volumes in lucos_configy aren't found on at least one host",
					"ok": (len(data["notOnHost"]) == 0),
					"debug": "Volumes not found on host: "+", ".join(data["notOnHost"]),
					"dependsOn": "lucos_configy",
				},
				"data-age": {
					"techDetail": "Whether the data being used to track backups is more than 2 hours old",
					"ok": (data_age < datetime.timedelta(hours=2)),
					"debug": "Last updated: "+str(data["update_time"]),
				},
				"host-tracking-failures": {
					"techDetail": "Whether any hosts' tracking failed on the last run",
					"ok": (len(data["hostsFailedTracking"]) == 0),
					"debug": "Hosts which failed tracking: "+", ".join(["{}: {}".format(host.domain, err) for host, err in data["hostsFailedTracking"].items()]),
					# When a host fails tracking, fetchAllInfo() schedules an automatic
					# retry 5 minutes later (see RETRY_DELAY_SECONDS in utils/tracking.py).
					# Monitoring polls every 60s, so failThreshold:5 lets the in-process
					# retry heal transient host blips (mDNS hiccups, single-poll network
					# flaps) before monitoring escalates. Persistent host failures still
					# alert at ~5-6 min, when the retry also fails.
					"failThreshold": 5,
				},
				"backup-without-original": {
					"techDetail": "Whether any backups exist for volumes or one-off files that are no longer present on their source host (indicating an unexpected deletion rather than a deliberate decommission — volumes no longer declared in configy are intentionally retained in backups and not flagged; one-off files are always flagged, since they have no configy declaration)",
					"ok": (len(data["backupsWithoutOriginals"]) == 0),
					"debug": "Backups without originals: "+", ".join(
						format_backup_without_original(bwo, data["backups"])
						for bwo in data["backupsWithoutOriginals"]
					),
				},
			},
			"metrics": {
				"host-count": {
					"techDetail": "The number of hosts being tracked for backups",
					"value": len(data["hosts"]),
				},
				"volume-count": {
					"techDetail": "The number of docker volumes found across all hosts",
					"value": len(data["volumes"]),
				},
			},
			"icon": "/icon.png",
			"network_only": True,
			"show_on_homepage": True,
		}

		# Add host-specific metrics & checks for each host
		for host, info in data["hosts"].items():
			output["checks"]["disk-space-{}".format(host)] = {
				"techDetail": "Whether more than 95% of disk space has been used on the host \"{}\"".format(info['domain']),
				"ok": info['disk']['used_percentage'] <= 95,
				"debug": "{}% of disk space used".format(info['disk']['used_percentage']),
			}
			output["metrics"]["disk-used-{}".format(host)] = {
				"techDetail": "Percentage of total disk space used on host \"{}\"".format(info['domain']),
				"value": info['disk']['used_percentage'],
			}

		# Remove debug output for checks which aren't failing
		for checkid in output["checks"]:
			if output["checks"][checkid]["ok"]:
				del output["checks"][checkid]["debug"]

		self.send_response(200)
		self.send_header("Content-type", "application/json")
		self.end_headers()
		self.wfile.write(bytes(json.dumps(output, indent="\t")+"\n\n", "utf-8"))
	def summaryController(self):
		checkAuth(self)
		data = getAllInfo()
		aithne_origin = os.environ.get("AITHNE_ORIGIN", "https://aithne.l42.eu")
		output = templateEnv.get_template("summary.html.jinja").render({**data, 'AITHNE_ORIGIN': aithne_origin})
		self.send_response(200)
		self.send_header("Content-type", "text/html")
		self.end_headers()
		self.wfile.write(bytes(output, "utf-8"))
	def hostController(self):
		checkAuth(self)
		hostname = self.parsed.path.replace("/hosts/", "")
		info = getAllInfo()
		aithne_origin = os.environ.get("AITHNE_ORIGIN", "https://aithne.l42.eu")
		if hostname in info['hosts']:
			output = templateEnv.get_template("host.html.jinja").render({
				'host': hostname,
				'info': info['hosts'][hostname],
				'update_time': info['update_time'],
				'AITHNE_ORIGIN': aithne_origin,
			})
			self.send_response(200)
			self.send_header("Content-type", "text/html")
			self.end_headers()
			self.wfile.write(bytes(output, "utf-8"))
		else:
			# If there's no data for the the hostname, check whether there's a matching failure log for that host
			for host in info['hostsFailedTracking']:
				if hostname == host.name:
					output = templateEnv.get_template("host-error.html.jinja").render({
						'host': host.name,
						'domain': host.domain,
						'update_time': info['update_time'],
						'AITHNE_ORIGIN': aithne_origin,
					})
					self.send_response(200)
					self.send_header("Content-type", "text/html")
					self.end_headers()
					self.wfile.write(bytes(output, "utf-8"))
					return
			# If there's no data and no error, then return 404
			self.send_error(404, "Host {} Not Found".format(hostname))
	def staticFileController(self, filename, contentType):
		template = open("resources/"+filename, 'rb')
		self.send_response(200)
		self.send_header("Content-type", contentType)
		self.end_headers()
		self.wfile.write(template.read())
		template.close()
	def claimRefresh(self, lock, last_refresh):
		"""Takes the lock, or sends a 429 if the last refresh was too recent or one is running now."""
		wait = 0
		if last_refresh is not None:
			age = (datetime.datetime.now(datetime.timezone.utc) - last_refresh).total_seconds()
			wait = MIN_REFRESH_INTERVAL_SECONDS - age
		if wait <= 0 and lock.acquire(blocking=False):
			return True
		self.send_response(429)
		self.send_header("Retry-After", str(int(wait) if wait > 0 else MIN_REFRESH_INTERVAL_SECONDS))
		self.end_headers()
		return False
	def refreshTrackingController(self):
		self.checkRefreshAuth()
		if self.method != "POST":
			self.send_response(405)
			self.send_header("Allow", "POST")
			self.end_headers()
			return
		try:
			last_refresh = getAllInfo()["update_time"]
		except TrackingNotReadyError:
			last_refresh = None  # No previous tracking data — allow the first refresh
		if not self.claimRefresh(_tracking_lock, last_refresh):
			return
		try:
			fetchAllInfo()
			self.send_response(303)
			self.send_header("Location", "/")
			self.end_headers()
		except Exception as error:
			self.send_response(500)
			self.send_header("Content-type", "text/plain")
			self.end_headers()
			self.wfile.write(bytes("Error refreshing tracking: "+str(error)+"\n\n", "utf-8"))
		finally:
			_tracking_lock.release()
	def refreshConfigController(self):
		global _last_config_refresh
		self.checkRefreshAuth()
		if self.method != "POST":
			self.send_response(405)
			self.send_header("Allow", "POST")
			self.end_headers()
			return
		if not self.claimRefresh(_config_lock, _last_config_refresh):
			return
		try:
			fetchConfig()
			_last_config_refresh = datetime.datetime.now(datetime.timezone.utc)
			self.send_response(303)
			self.send_header("Location", "/")
			self.end_headers()
		except Exception as error:
			self.send_response(500)
			self.send_header("Content-type", "text/plain")
			self.end_headers()
			self.wfile.write(bytes("Error fetching config: "+str(error)+"\n\n", "utf-8"))
		finally:
			_config_lock.release()




if __name__ == "__main__":
	server = ThreadingHTTPServer(('', port), BackupsHandler)
	print("Server started on port %s" % (port), flush=True)
	server.serve_forever()
