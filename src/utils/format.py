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
