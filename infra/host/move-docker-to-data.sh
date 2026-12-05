#!/usr/bin/env bash
# Moves Docker and containerd storage to /data using bind mounts.
# Originals are removed only after Docker reports the same images, containers and
# volumes from the new location. Any earlier failure restores the original setup.
#
#   sudo bash infra/host/move-docker-to-data.sh
set -euo pipefail

TARGET=/data/system
DIRS=(docker containerd)
STAMP=$(date +%Y%m%d%H%M%S)
FSTAB_BACKUP=/etc/fstab.bak-docker-$STAMP

die() { echo "ABORT: $*" >&2; exit 1; }

inventory() {
  docker images --no-trunc --format '{{.Repository}}:{{.Tag}} {{.ID}}' | sort
  docker ps -a --no-trunc --format '{{.ID}}' | sort
  docker volume ls --format '{{.Name}}' | sort
}

start_services() { systemctl start containerd docker.socket docker; }
stop_services() { systemctl stop docker.socket docker containerd; }

[[ $EUID -eq 0 ]] || die "run as root"
findmnt /data >/dev/null || die "/data is not mounted"
for d in "${DIRS[@]}"; do
  [[ -d /var/lib/$d ]] || die "/var/lib/$d not found"
  findmnt "/var/lib/$d" >/dev/null && die "/var/lib/$d is already a mount point"
  [[ -e $TARGET/$d ]] && die "$TARGET/$d already exists"
done

need=$(du -sxk /var/lib/docker /var/lib/containerd | awk '{s+=$1} END {print s}')
free=$(df -k --output=avail /data | tail -1)
((free > need + 5 * 1024 * 1024)) || die "not enough space on /data (need ${need}K, free ${free}K)"

before=$(inventory)
cp /etc/fstab "$FSTAB_BACKUP"

rollback() {
  trap - ERR
  echo "Restoring the original Docker storage..." >&2
  stop_services || true
  for d in "${DIRS[@]}"; do
    findmnt "/var/lib/$d" >/dev/null && umount "/var/lib/$d"
    if [[ -d /var/lib/$d.old-$STAMP ]]; then
      rmdir "/var/lib/$d" 2>/dev/null || true
      mv "/var/lib/$d.old-$STAMP" "/var/lib/$d"
    fi
    rm -f "/etc/systemd/system/$d.service.d/data-mount.conf"
    rm -rf "${TARGET:?}/$d"
  done
  cp "$FSTAB_BACKUP" /etc/fstab
  systemctl daemon-reload
  start_services
}
trap rollback ERR

echo "Stopping Docker..."
stop_services
for _ in $(seq 30); do
  pgrep -f containerd-shim >/dev/null || break
  sleep 1
done
if pgrep -f containerd-shim >/dev/null ||
  findmnt -rn -o TARGET | grep -qE '^/var/lib/(docker|containerd)/'; then
  echo "Containers or mounts are still active; nothing was moved." >&2
  false
fi

mkdir -p "$TARGET"
for d in "${DIRS[@]}"; do
  echo "Copying /var/lib/$d (this takes several minutes)..."
  rsync -aHAXS --numeric-ids "/var/lib/$d/" "$TARGET/$d/"
done

for d in "${DIRS[@]}"; do
  mv "/var/lib/$d" "/var/lib/$d.old-$STAMP"
  mkdir "/var/lib/$d"
  chmod --reference="/var/lib/$d.old-$STAMP" "/var/lib/$d"
  echo "$TARGET/$d /var/lib/$d none bind,nofail,x-systemd.requires-mounts-for=/data 0 0" >>/etc/fstab
  # Never let the service start on an empty directory if /data is missing.
  mkdir -p "/etc/systemd/system/$d.service.d"
  printf '[Unit]\nRequiresMountsFor=/var/lib/%s\n' "$d" >"/etc/systemd/system/$d.service.d/data-mount.conf"
done
systemctl daemon-reload
for d in "${DIRS[@]}"; do mount "/var/lib/$d"; done

echo "Starting Docker from the new location..."
start_services
for _ in $(seq 60); do
  docker info >/dev/null 2>&1 && break
  sleep 1
done
after=$(inventory)
if [[ $before != "$after" ]]; then
  echo "Inventory differs after the move:" >&2
  diff <(echo "$before") <(echo "$after") >&2 || true
  false
fi
trap - ERR

echo "Verified: images, containers and volumes match. Removing the old copies..."
for d in "${DIRS[@]}"; do rm -rf "/var/lib/$d.old-$STAMP"; done
df -h / /data
