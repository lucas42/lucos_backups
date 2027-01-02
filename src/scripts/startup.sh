#!/bin/sh
set -e

# The scripts which send Loganne events only run later, from cron, so check what they need now
for name in SYSTEM LOGANNE_ENDPOINT KEY_LUCOS_LOGANNE; do
	if [ -z "$(printenv "$name" | tr -d '[:space:]')" ]; then
		echo "$name environment variable not set" >&2
		exit 1
	fi
done

# printenv doesn't quote values, which is a problem if one contains a space or newline
# So do some hacky regexes to quote stuff
env -0 | sed 's/"/\\"/g' | sed -z "s/\n/\\\\n/g" | sed 's/\x0/\n/g'| sed 's/=/="/' | sed 's/$/"/g' | sed 's/\\n/\n/g' > .env

[ -p /var/log/cron.log ] || mkfifo /var/log/cron.log
/usr/sbin/crond
cat <> /var/log/cron.log&

source scripts/init-agent.sh

pipenv run python -m server