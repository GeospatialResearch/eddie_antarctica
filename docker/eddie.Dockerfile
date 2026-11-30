# Copyright © 2021-2026 Geospatial Research Institute Toi Hangarau
# LICENSE: https://github.com/GeospatialResearch/eddie_antarctica/blob/master/LICENSE
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

# Main Dockerfile for setting up services defined in docker-compose.yml.

# Demo server only: stage 1 is built on a laptop and loaded on the droplet (it can't run the conda solve)
FROM adt-venv:57 AS build

FROM lparkinson/bg_flood:v0.9 AS runtime
# BG_Flood stage for running the digital twin. Reduces image size significantly if we use a multi-stage build
WORKDIR /app

USER root

# Install health-checker tool that allows us to run commands when checking root endpoint to check if service is available
ADD --chmod=555 https://github.com/gruntwork-io/health-checker/releases/download/v0.0.8/health-checker_linux_amd64 \
 /usr/local/bin/health-checker

RUN <<EOF
    # Install dependencies
    apt-get update
    apt-get install -y --no-install-recommends \
      acl \
      ca-certificates \
      curl \
      gettext-base
    # Cleanup image and remove junk
    rm -fr /var/lib/apt/lists/*
    # Remove unused packages. Keep curl for health checking in docker-compose
    apt-get purge -y ca-certificates

    # Create stored data dir inside image, in case it does not get mounted (such as when deploying on AWS)
    mkdir /stored_data
    # Allow permissions for nonroot user
    setfacl -R -d -m u:nonroot:rwx /stored_data
    setfacl -R -m u:nonroot:rwx /stored_data
    # Create geoserver shared directory
    mkdir /stored_data/geoserver

    # Create PyWPS required logging and output directories
    for NEW_DIRECTORY in "outputs" "workdir" "logs"
    do
        mkdir "$NEW_DIRECTORY"
        setfacl -R -d -m u:nonroot:rwx "$NEW_DIRECTORY"
        setfacl -R -m u:nonroot:rwx "$NEW_DIRECTORY"
    done

    # tmp holds the beat schedule (-s in celery_worker_entrypoint.sh).
    # chown all the nonroot-written dirs, as setfacl alone is not enough: some storage drivers
    # (Docker Desktop on WSL2) drop ACLs on image export.
    mkdir tmp
    chown -R nonroot tmp outputs workdir logs
EOF

# Copy python virtual environment from build layer
COPY --chown=root:root --chmod=555 --from=build /venv /venv

# Copy source files and essential runtime files
COPY --chown=root:root --chmod=444 selected_polygon.geojson .
COPY --chown=root:root --chmod=555 src src/
# The core ships the PyWPS config and the backend entrypoint that fills it in
COPY --chown=root:root --chmod=555 lib/eddie/src/backend_entrypoint.sh src/
COPY --chown=nonroot:nonroot --chmod=644 lib/eddie/src/pywps.cfg src/

USER nonroot
