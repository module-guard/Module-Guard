#!/bin/sh
# Creates the OS users, groups, directories and modes of the OCI broker deployment.
# Idempotent. Needs root. Set MG_ROOT=/some/prefix to provision inside a chroot/container (tests).
# It never touches existing accounts other than creating the mg-* ones, and never the Docker config.
set -eu
ROOT="${MG_ROOT:-}"

group() { getent group "$1" >/dev/null || groupadd --system "$1"; }
user()  { # user name primary-group [extra groups...]
  name="$1"; primary="$2"; shift 2
  getent passwd "$name" >/dev/null || \
    useradd --system --no-create-home --shell /usr/sbin/nologin --gid "$primary" "$name"
  for g in "$@"; do usermod -a -G "$g" "$name"; done
}
put() { # path owner:group mode kind
  case "$4" in dir) mkdir -p "$ROOT$1";; file) [ -e "$ROOT$1" ] || : > "$ROOT$1";; esac
  chown "$2" "$ROOT$1"; chmod "$3" "$ROOT$1"
}

for g in mg-broker mg-api mg-supervisor-a mg-supervisor-b mg-broker-clients mg-snapshots; do group "$g"; done
# Worker identity inside containers: a fixed uid with no host login and no group. Reserved only if
# the uid/gid are still free (an image or host that already uses 10001 keeps its own account).
WUID="${MG_WORKER_UID:-10001}"
if ! getent passwd "$WUID" >/dev/null && ! getent group "$WUID" >/dev/null; then
  groupadd --system --gid "$WUID" mg-worker
  useradd --system --no-create-home --shell /usr/sbin/nologin --uid "$WUID" --gid "$WUID" mg-worker
fi

user mg-broker mg-broker mg-snapshots            # owns the Docker daemon socket and the HMAC table
user mg-api mg-api mg-snapshots                  # NOT in mg-broker-clients: cannot reach the broker
user mg-supervisor-a mg-supervisor-a mg-broker-clients
user mg-supervisor-b mg-supervisor-b mg-broker-clients

put /etc/mg root:root 0755 dir
put /etc/mg/broker mg-broker:mg-broker 0700 dir
put /etc/mg/broker/broker.json mg-broker:mg-broker 0600 file        # holds every HMAC key
put /etc/mg/supervisor-a mg-supervisor-a:mg-supervisor-a 0700 dir
put /etc/mg/supervisor-a/supervisor.key mg-supervisor-a:mg-supervisor-a 0400 file
put /etc/mg/supervisor-b mg-supervisor-b:mg-supervisor-b 0700 dir
put /etc/mg/supervisor-b/supervisor.key mg-supervisor-b:mg-supervisor-b 0400 file
put /etc/mg/egress mg-broker:mg-broker 0700 dir
put /etc/mg/egress/openai.key mg-broker:mg-broker 0400 file         # only the egress gateway reads it
put /run/mg-docker mg-broker:mg-broker 0700 dir                     # the dedicated daemon's socket
put /run/mg-broker mg-broker:mg-broker-clients 2750 dir             # setgid: sockets inherit the group
put /var/lib/mg root:root 0755 dir
put /var/lib/mg/snapshots mg-api:mg-snapshots 0750 dir
echo "provisioned (root prefix: '${ROOT:-/}')"
