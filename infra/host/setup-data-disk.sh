#!/usr/bin/env bash
# Creates ONE new ext4 partition in the 50 GiB unallocated gap and mounts it at /data.
# Existing partitions are never resized, moved or formatted.
#
#   bash infra/host/setup-data-disk.sh --check   # read-only checks, no root needed
#   sudo bash infra/host/setup-data-disk.sh      # apply (asks for confirmation)
set -euo pipefail

DISK=/dev/nvme0n1
PART_NUM=8
PART="${DISK}p${PART_NUM}"
GAP_START=656412672
GAP_END=761270271
GAP_SIZE=$((GAP_END - GAP_START + 1))
LABEL=ubuntu-data
MOUNT=/data
SYS=/sys/class/block

die() { echo "ABORT: $*" >&2; exit 1; }

sys() { cat "$SYS/$(basename "$1")/$2"; }

check_layout() {
  [[ -b $DISK ]] || die "$DISK not found"
  local p start end
  for p in "$SYS/$(basename "$DISK")"p*; do
    p=$(basename "$p")
    [[ $p == "$(basename "$PART")" ]] && continue
    start=$(cat "$SYS/$p/start")
    end=$((start + $(cat "$SYS/$p/size") - 1))
    if ((start <= GAP_END && end >= GAP_START)); then
      die "$p overlaps the target gap; the disk layout differs from what was inspected"
    fi
  done
  if [[ -b $PART ]]; then
    [[ $(sys "$PART" start) == "$GAP_START" && $(sys "$PART" size) == "$GAP_SIZE" ]] ||
      die "$PART already exists with a different position or size"
    echo "OK: $PART already exists exactly in the gap"
  else
    echo "OK: sectors $GAP_START-$GAP_END ($((GAP_SIZE / 2097152)) GiB) are unallocated"
  fi
}

check_layout
[[ ${1:-} == --check ]] && exit 0

[[ $EUID -eq 0 ]] || die "run with sudo"
[[ -n ${SUDO_USER:-} ]] || die "run through sudo from your normal account"
for tool in sgdisk partx mkfs.ext4 blkid findmnt; do
  command -v "$tool" >/dev/null || die "missing tool: $tool"
done

echo
echo "This creates partition $PART_NUM on $DISK in the unallocated gap, formats ONLY $PART"
echo "as ext4 and mounts it at $MOUNT. Back up important data first."
read -r -p "Type CREATE to continue: " answer
[[ $answer == CREATE ]] || die "not confirmed"

backup="/home/$SUDO_USER/$(basename "$DISK")-gpt-$(date +%Y%m%d%H%M%S).bak"
sgdisk --backup="$backup" "$DISK"
chown "$SUDO_USER:" "$backup"
echo "Partition table backed up to $backup"

if [[ ! -b $PART ]]; then
  sgdisk -n "$PART_NUM:$GAP_START:$GAP_END" -t "$PART_NUM:8300" -c "$PART_NUM:$LABEL" "$DISK"
  partx --add --nr "$PART_NUM" "$DISK" || true
  udevadm settle
fi
[[ -b $PART ]] || die "$PART did not appear; reboot and run this script again"
check_layout

if [[ $(blkid -p -s LABEL -o value "$PART" 2>/dev/null || true) == "$LABEL" ]]; then
  echo "$PART is already formatted"
else
  findmnt -S "$PART" >/dev/null && die "$PART is mounted"
  # -F: the gap may hold stale signatures from the shrunk Windows volume.
  mkfs.ext4 -F -L "$LABEL" "$PART"
fi

uuid=$(blkid -p -s UUID -o value "$PART")
[[ -n $uuid ]] || die "no filesystem UUID on $PART"
mkdir -p "$MOUNT"
if ! grep -q "$uuid" /etc/fstab; then
  awk -v m="$MOUNT" '!/^#/ && $2 == m {found=1} END {exit !found}' /etc/fstab &&
    die "/etc/fstab already has another entry for $MOUNT"
  cp /etc/fstab "/etc/fstab.bak-$(date +%Y%m%d%H%M%S)"
  echo "UUID=$uuid $MOUNT ext4 defaults,nofail 0 2" >>/etc/fstab
fi
findmnt "$MOUNT" >/dev/null || mount "$MOUNT"
mkdir -p "$MOUNT/proposal_creator" "$MOUNT/cache"
chown "$SUDO_USER:" "$MOUNT/proposal_creator" "$MOUNT/cache"

echo
echo "Done:"
df -h / "$MOUNT"
echo
echo "Docker storage sizes (read-only measurement, nothing is moved):"
du -sh /var/lib/docker /var/lib/containerd 2>/dev/null || true
