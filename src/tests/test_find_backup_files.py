"""
Runs the real `find` command GnuShell sends to source hosts.  It runs there as an
unprivileged user, and the paused-capture mirrors under .staging/ keep their
volume's ownership (e.g. 0700 postgres), so find must not descend into them.
"""
import os
import shutil
import subprocess
import tempfile
from unittest.mock import MagicMock
from classes.shell import GnuShell


def test_unreadable_mirror_does_not_break_the_listing():
	# Not tmp_path: its parents are private to the user running the tests.
	root = tempfile.mkdtemp()
	mirror = os.path.join(root, "local", ".staging", "vol")
	try:
		os.makedirs(os.path.join(root, "local", "volume"))
		os.makedirs(mirror)
		for path in (os.path.join(root, "local", "volume", "vol.2026-01-01.tar.gz"), os.path.join(mirror, "page")):
			open(path, "w").close()
		os.chmod(root, 0o755)
		os.chmod(mirror, 0)

		connection = MagicMock()
		GnuShell(connection, root + "/").find_backup_files()
		# Root can read anything, so drop to nobody if necessary.
		unprivileged = {"user": "nobody"} if os.geteuid() == 0 else {}
		result = subprocess.run(connection.run.call_args[0][0], shell=True, cwd="/", capture_output=True, text=True, **unprivileged)

		assert result.returncode == 0, result.stderr
		assert [line.split("\t")[2] for line in result.stdout.splitlines()] == [root + "/local/volume/vol.2026-01-01.tar.gz"]
	finally:
		os.chmod(mirror, 0o700)
		shutil.rmtree(root)
