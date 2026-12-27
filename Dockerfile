FROM lucas42/lucos_navbar:2.3.2 AS navbar
# Must be a STABLE CPython release. Pre-release tags (3.15.0aN/bN/rcN) build
# fine but break at runtime: binary wheels published for cp3XX are compiled
# against a later pre-release with a wider C-API type-slot table, so importing
# them dies with "unknown slot ID N". This took backups down for 15h on
# 2026-08-17 (see lucas42/lucos_backups#390).
FROM python:3.15.3-alpine AS app
ARG VERSION
ENV VERSION=$VERSION

WORKDIR /usr/src/app

# rsync is used by the incremental backup strategy (ADR-0002): this same image
# is run as a container on the source host to perform `rsync --link-dest`
# snapshots, so the binary ships in the versioned image rather than being
# installed on any host.
RUN apk add sed curl openssh-client rsync
# Pinned so that builds don't change behaviour with new pipenv releases.
RUN pip install pipenv==2026.7.1

COPY src/backups.cron .
RUN cat backups.cron | crontab -
RUN rm backups.cron
COPY src/*.sh .

COPY src/Pipfile* ./
# sync installs strictly from Pipfile.lock, never re-resolving from PyPI.
RUN pipenv sync

COPY src /usr/src/app
COPY --from=navbar lucos_navbar.js resources/

# Runs the suite against the shipped interpreter and dependency set. CI builds
# this target; see .circleci/config.yml.
FROM app AS test
# GNU find, as on source hosts, so tests can run the commands sent to them.
RUN apk add findutils
RUN pipenv sync --dev
CMD [ "pipenv", "run", "python", "-m", "pytest", "tests/", "-q"]

# Shipped stage is pinned via docker-compose.yml's build.target: production,
# not by stage order (lucas42/lucos_backups#396).
FROM app AS production
CMD [ "./scripts/startup.sh"]