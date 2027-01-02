"""
The container must not start without what the cron scripts need to send
Loganne events, as the server alone would still look healthy.
"""
import os
import subprocess

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "startup.sh")
VARIABLES = ["SYSTEM", "LOGANNE_ENDPOINT", "KEY_LUCOS_LOGANNE"]


@pytest.mark.parametrize("name", VARIABLES)
@pytest.mark.parametrize("value", [None, "", " \n"])
def test_startup_refused_without_loganne_variables(tmp_path, name, value):
	env = {"PATH": os.environ["PATH"], **{variable: "set" for variable in VARIABLES}}
	if value is None:
		del env[name]
	else:
		env[name] = value
	# Run from an empty directory, so a missing check can't overwrite a real .env
	result = subprocess.run(["sh", SCRIPT], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=10)
	assert result.returncode == 1
	assert result.stderr == name + " environment variable not set\n"
