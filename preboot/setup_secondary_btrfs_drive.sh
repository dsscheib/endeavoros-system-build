#!/usr/bin/env bash
# Configure the secondary Samsung SSD 970 EVO NVMe drive: install PCIe/APST
# power-management udev rules and mount or format its @data/@snapshots Btrfs pool.
set -euo pipefail

PREBOOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SCRIPT_DIR=$(cd "$PREBOOT_DIR/.." && pwd)
# shellcheck source=common.sh
source "$SCRIPT_DIR/common.sh"

DEFAULT_DISK_BY_ID="/dev/disk/by-id/nvme-Samsung_SSD_970_EVO_500GB_S5H7NS0NB35276F"
UDEV_RULE_NAME="99-samsung-970-evo-nvme.rules"
MOUNT_DATA="/mnt/data"
MOUNT_SNAPSHOTS="/mnt/data/.snapshots"
FSTAB="/etc/fstab"
BTRFS_OPTS_BASE="defaults,noatime,compress=zstd:1,ssd,discard=async,space_cache=v2,nofail"
SECONDARY_TOP_MNT=""

usage() {
  die "Usage: sudo $0 [--format [--force]] [DISK]"
}

install_nvme_udev_rules() {
  local rule_src="$SCRIPT_DIR/resources/udev/$UDEV_RULE_NAME"
  local rule_dst="/etc/udev/rules.d/$UDEV_RULE_NAME"
  [[ -f "$rule_src" ]] || die "Missing udev rule resource: $rule_src"
  install -D -o root -g root -m 0644 "$rule_src" "$rule_dst"
  udevadm control --reload-rules
  udevadm trigger --subsystem-match=nvme --subsystem-match=pci
  udevadm settle
  log_info "Installed and triggered $rule_dst."
}

verify_nvme_power_settings() {
  local pci_devices_dir=$1 pci_dir nvme_dir port_dir val
  local found=0
  for pci_dir in "$pci_devices_dir"/*; do
    [[ -f "$pci_dir/vendor" && -f "$pci_dir/device" ]] || continue
    if [[ $(<"$pci_dir/vendor") == "0x144d" && $(<"$pci_dir/device") == "0xa808" ]]; then
      found=1
      for attr in "link/l1_2_aspm:0" "link/l1_2_pcipm:0" "d3cold_allowed:0" "power/control:on"; do
        local name=${attr%%:*} expected=${attr##*:}
        if [[ -f "$pci_dir/$name" ]]; then
          val=$(<"$pci_dir/$name")
          [[ "$val" == "$expected" ]] || die "Expected $pci_dir/$name=$expected, got $val"
        fi
      done
      port_dir=$(readlink -f -- "$pci_dir/..")
      if [[ -f "$port_dir/vendor" && -f "$port_dir/power/control" ]]; then
        val=$(<"$port_dir/power/control")
        [[ "$val" == "on" ]] || die "Expected $port_dir/power/control=on, got $val"
      fi
      for nvme_dir in "$pci_dir"/nvme/nvme*; do
        [[ -d "$nvme_dir" ]] || continue
        if [[ -f "$nvme_dir/power/pm_qos_latency_tolerance_us" ]]; then
          val=$(<"$nvme_dir/power/pm_qos_latency_tolerance_us")
          [[ "$val" == "5500" ]] || die "Expected $nvme_dir/power/pm_qos_latency_tolerance_us=5500, got $val"
        fi
      done
    fi
  done
  (( found )) || log_warn "Samsung 970 EVO PCI controller (144d:a808) not currently detected on PCIe bus."
}

resolve_target_disk() {
  local explicit=${1:-} candidate
  if [[ -n "$explicit" ]]; then
    [[ -b "$explicit" ]] || die "Target block device does not exist: $explicit"
    readlink -f -- "$explicit"
    return
  fi
  if [[ -b "$DEFAULT_DISK_BY_ID" ]]; then
    readlink -f -- "$DEFAULT_DISK_BY_ID"
    return
  fi
  local -a matches=()
  for candidate in /sys/class/nvme/nvme*; do
    [[ -f "$candidate/device/vendor" && -f "$candidate/device/device" ]] || continue
    if [[ $(<"$candidate/device/vendor") == "0x144d" && $(<"$candidate/device/device") == "0xa808" ]]; then
      local blk
      for blk in "$candidate"/nvme*n1; do
        [[ -d "$blk" && -b "/dev/${blk##*/}" ]] && matches+=("/dev/${blk##*/}")
      done
    fi
  done
  (( ${#matches[@]} == 1 )) || die "Could not uniquely auto-detect Samsung 970 EVO disk; pass DISK explicitly."
  readlink -f -- "${matches[0]}"
}

source_uses_disk() {
  local src=${1%%\[*} disk=$2
  [[ -n "$src" ]] || return 1
  local resolved_disk cur resolved_cur parent next_line
  resolved_disk=$(readlink -f -- "$disk" 2>/dev/null || printf '%s' "$disk")
  local -A seen=()
  local -a queue=("$src")
  local steps=0

  while (( ${#queue[@]} > 0 && steps < 64 )); do
    cur=${queue[0]}
    queue=("${queue[@]:1}")
    [[ -n "$cur" && -z ${seen[$cur]:-} ]] || continue
    seen[$cur]=1
    ((steps += 1))
    resolved_cur=$(readlink -f -- "$cur" 2>/dev/null || printf '%s' "$cur")
    if [[ "$cur" == "$disk" || "$resolved_cur" == "$resolved_disk" ]]; then
      return 0
    fi
    while IFS= read -r parent; do
      [[ -n "$parent" ]] || continue
      if [[ "$parent" == /* ]]; then
        queue+=("$parent")
      else
        queue+=("/dev/$parent")
      fi
    done < <(lsblk -dnro PKNAME "$cur" 2>/dev/null || true)
  done

  while IFS= read -r next_line; do
    [[ -n "$next_line" ]] || continue
    resolved_cur=$(readlink -f -- "$next_line" 2>/dev/null || printf '%s' "$next_line")
    if [[ "$src" == "$next_line" || "$(readlink -f -- "$src" 2>/dev/null || printf '%s' "$src")" == "$resolved_cur" ]]; then
      return 0
    fi
  done < <(lsblk -lnro PATH "$disk" 2>/dev/null || true)
  return 1
}

verify_disk_is_secondary() {
  local disk=$1 mp src swap_dev swap_type
  [[ $(lsblk -dnro TYPE "$disk" 2>/dev/null || true) == "disk" ]] || die "Target must be a whole disk block device: $disk"

  for mp in / /boot /boot/efi /efi /recovery /home /.snapshots /swap; do
    src=$(findmnt -n -o SOURCE --mountpoint "$mp" 2>/dev/null || true)
    [[ -n "$src" ]] || continue
    if source_uses_disk "$src" "$disk"; then
      die "Refusing to operate on system disk $disk (backing $mp)."
    fi
  done

  local swaps_file=${EOS_SWAPS_FILE:-/proc/swaps}
  if [[ -r "$swaps_file" ]]; then
    while read -r swap_dev swap_type _; do
      [[ "$swap_dev" == /* && "$swap_type" != "file" ]] || continue
      if source_uses_disk "$swap_dev" "$disk"; then
        die "Refusing to operate on system disk $disk (backing active swap $swap_dev)."
      fi
    done < <(awk 'NR > 1 {print $1, $2}' "$swaps_file")
  fi
}

unmount_existing_target_mounts() {
  local disk=$1 mp src parent
  for mp in "$MOUNT_SNAPSHOTS" "$MOUNT_DATA"; do
    if findmnt -n --mountpoint "$mp" >/dev/null 2>&1; then
      src=$(findmnt -n -o SOURCE --mountpoint "$mp")
      src=${src%%\[*}
      parent=$(lsblk -dnro PKNAME "$src" 2>/dev/null || true)
      if [[ "$src" == "$disk" || "/dev/$parent" == "$disk" ]]; then
        umount "$mp"
      else
        die "Mountpoint $mp is already mounted from another device ($src)."
      fi
    fi
  done

  local mounted
  mounted=$(lsblk -lnro MOUNTPOINT "$disk" | awk 'NF {print; exit}')
  [[ -z "$mounted" ]] || die "Disk $disk has active mounts ($mounted); unmount them first."
}

# Print the partition to configure. A refused --format must not unmount anything first.
prepare_secondary_partition() {
  local disk=$1 do_format=$2 do_force=$3
  if (( do_format )); then
    verify_disk_unformatted_or_forced "$disk" "$do_force"
    unmount_existing_target_mounts "$disk" >&2
    partition_and_format_disk "$disk"
  else
    unmount_existing_target_mounts "$disk" >&2
    locate_existing_btrfs_partition "$disk"
  fi
}

verify_disk_unformatted_or_forced() {
  local disk=$1 force=${2:-0} dev fs found=""
  (( force )) && return 0
  while IFS= read -r dev; do
    [[ -n "$dev" ]] || continue
    fs=$(blkid -s TYPE -o value "$dev" 2>/dev/null || true)
    if [[ -n "$fs" ]]; then
      found+="${dev}($fs) "
    fi
  done < <(
    printf '%s\n' "$disk"
    lsblk -lnro PATH "$disk" 2>/dev/null || true
  )
  [[ -z "$found" ]] || die "Existing filesystem(s) detected on $disk: ${found% }; pass --format --force to erase."
}

is_block_device() {
  [[ -b "$1" ]]
}

partition_and_format_disk() {
  local disk=$1 part
  log_info "Partitioning $disk with GPT and formatting Btrfs label 'data'..." >&2
  parted -s -a optimal "$disk" mklabel gpt mkpart data btrfs 1MiB 100% >&2
  partprobe "$disk" >&2
  udevadm settle >&2

  part=$(lsblk -lnro PATH,TYPE "$disk" | awk '$2 == "part" {print $1; exit}')
  if [[ -z "$part" ]] || ! is_block_device "$part"; then
    die "Failed to locate newly created partition on $disk."
  fi
  mkfs.btrfs -f -L data "$part" >&2
  udevadm trigger --name-match="${part##*/}" >&2
  udevadm settle >&2
  printf '%s\n' "$part"
}

locate_existing_btrfs_partition() {
  local disk=$1 parts fstype
  parts=$(lsblk -lnro PATH,TYPE "$disk" | awk '$2 == "part" {print $1}')
  [[ -n "$parts" && "$parts" != *$'\n'* ]] || die "Expected a single partition on $disk; pass --format to repartition and format."
  fstype=$(blkid -s TYPE -o value "$parts" 2>/dev/null || true)
  [[ "$fstype" == "btrfs" ]] || die "Partition $parts is not Btrfs (detected '${fstype:-none}'); pass --format to initialize it."
  printf '%s\n' "$parts"
}

cleanup_secondary_workspace() {
  local status=$?
  trap - EXIT
  if [[ -n ${SECONDARY_TOP_MNT:-} ]]; then
    if findmnt -n --mountpoint "$SECONDARY_TOP_MNT" >/dev/null 2>&1; then
      if umount "$SECONDARY_TOP_MNT"; then
        if [[ -d "$SECONDARY_TOP_MNT" ]]; then
          rmdir -- "$SECONDARY_TOP_MNT" || true
        fi
      else
        log_warn "Unmount failed for $SECONDARY_TOP_MNT; leaving mountpoint intact."
        status=1
      fi
    elif [[ -d "$SECONDARY_TOP_MNT" ]]; then
      rmdir -- "$SECONDARY_TOP_MNT" || true
    fi
    SECONDARY_TOP_MNT=""
  fi
  if [[ -n ${WORK_DIR:-} ]]; then
    rm -rf -- "$WORK_DIR" || status=1
  fi
  exit "$status"
}

ensure_subvolumes() {
  local part=$1 mount_root="/run" resolved_root resolved_work=""
  # Keep mounted subvolid=5 outside WORK_DIR so rm -rf in workspace cleanup can never touch pool data.
  if [[ $EUID -ne 0 && -n ${SECONDARY_MOUNT_ROOT:-} ]]; then
    mount_root=$SECONDARY_MOUNT_ROOT
  fi
  [[ -d "$mount_root" && ! -L "$mount_root" ]] || die "Invalid secondary mount root: $mount_root"
  resolved_root=$(readlink -f -- "$mount_root")
  if [[ -n ${WORK_DIR:-} ]]; then
    resolved_work=$(readlink -f -- "$WORK_DIR")
    if [[ "$resolved_root" == "$resolved_work" || "$resolved_root" == "$resolved_work/"* ]]; then
      die "Secondary mount root must stay outside WORK_DIR: $mount_root"
    fi
  fi
  SECONDARY_TOP_MNT=$(mktemp -d "$resolved_root/eos-secondary-btrfs.XXXXXX")
  chmod 0700 "$SECONDARY_TOP_MNT"
  mount -t btrfs -o subvolid=5 "$part" "$SECONDARY_TOP_MNT"
  if ! btrfs subvolume show "$SECONDARY_TOP_MNT/@data" >/dev/null 2>&1; then
    btrfs subvolume create "$SECONDARY_TOP_MNT/@data" >/dev/null
    log_info "Created Btrfs subvolume @data."
  fi
  if ! btrfs subvolume show "$SECONDARY_TOP_MNT/@snapshots" >/dev/null 2>&1; then
    btrfs subvolume create "$SECONDARY_TOP_MNT/@snapshots" >/dev/null
    log_info "Created Btrfs subvolume @snapshots."
  fi
  umount "$SECONDARY_TOP_MNT"
  rmdir -- "$SECONDARY_TOP_MNT"
  SECONDARY_TOP_MNT=""
}

render_secondary_fstab() {
  local fstab=$1 uuid=$2
  awk -v uuid="$uuid" -v mnt_data="$MOUNT_DATA" -v mnt_snap="$MOUNT_SNAPSHOTS" -v base_opts="$BTRFS_OPTS_BASE" '
    BEGIN { OFS = "\t" }
    /^[[:space:]]*#/ || /^[[:space:]]*$/ { print; next }
    $2 == mnt_data || $2 == mnt_snap { next }
    { print }
    END {
      print "UUID=" uuid, mnt_data, "btrfs", base_opts ",subvol=@data", 0, 0
      print "UUID=" uuid, mnt_snap, "btrfs", base_opts ",subvol=@snapshots", 0, 0
    }
  ' "$fstab"
}

configure_user_links() {
  local user_home=$1 uid=$2 gid=$3
  [[ -n "$user_home" && -d "$user_home" ]] || return 0

  if [[ -L "$user_home/data" || ! -e "$user_home/data" ]]; then
    ln -sfn "$MOUNT_DATA" "$user_home/data"
    chown -h "$uid:$gid" "$user_home/data"
  else
    log_warn "Skipping symlink $user_home/data because a non-symlink path already exists."
  fi

  local data_downloads="$MOUNT_DATA/Downloads"
  local user_downloads="$user_home/Downloads"
  mkdir -p "$data_downloads"
  chown "$uid:$gid" "$data_downloads"
  chmod 0755 "$data_downloads"

  if [[ -d "$user_downloads" && ! -L "$user_downloads" ]]; then
    local real_downloads mount_targets mount_target
    real_downloads=$(readlink -f -- "$user_downloads")
    mount_targets=$(findmnt -rn -o TARGET) || die "Failed to inspect mount points before migrating $user_downloads."
    while IFS= read -r mount_target; do
      [[ -n "$mount_target" ]] || continue
      if [[ "$mount_target" == "$real_downloads" || "$mount_target" == "$real_downloads/"* ]]; then
        die "Refusing to migrate $user_downloads across mounted filesystem $mount_target."
      fi
    done <<< "$mount_targets"
    cp -a --one-file-system --backup=numbered -- "$user_downloads/." "$data_downloads/"
    chown "$uid:$gid" "$data_downloads"
    chmod 0755 "$data_downloads"
    rm -rf --one-file-system -- "$user_downloads"
  fi
  if [[ -L "$user_downloads" || ! -e "$user_downloads" ]]; then
    ln -sfn "$data_downloads" "$user_downloads"
    chown -h "$uid:$gid" "$user_downloads"
  else
    log_warn "Skipping symlink $user_downloads because a non-directory path already exists."
  fi
}

verify_secondary_mount() {
  local target=$1 fsroot=$2 uuid=$3
  [[ $(findmnt -n -o FSTYPE --mountpoint "$target") == btrfs &&
     $(findmnt -n -o FSROOT --mountpoint "$target") == "$fsroot" &&
     $(findmnt -n -o UUID --mountpoint "$target") == "$uuid" ]]
}

update_fstab_and_mount() {
  local part=$1 target_user=$2 uuid rendered staged backup verify_output mounted_data=0
  uuid=$(blkid -s UUID -o value "$part")
  [[ -n "$uuid" ]] || die "Could not determine Btrfs UUID for $part."

  # findmnt --verify fails for fstab targets that do not exist, and $MOUNT_SNAPSHOTS
  # lives inside @data, so mount @data and create it there before validating.
  mkdir -p "$MOUNT_DATA"
  if ! findmnt -n --mountpoint "$MOUNT_DATA" >/dev/null 2>&1; then
    mount -t btrfs -o "$BTRFS_OPTS_BASE,subvol=@data" "UUID=$uuid" "$MOUNT_DATA"
    mounted_data=1
  fi
  if ! verify_secondary_mount "$MOUNT_DATA" /@data "$uuid"; then
    (( ! mounted_data )) || umount "$MOUNT_DATA"
    die "Failed to verify $MOUNT_DATA mount."
  fi
  mkdir -p "$MOUNT_SNAPSHOTS"

  rendered="$WORK_DIR/fstab"
  render_secondary_fstab "$FSTAB" "$uuid" > "$rendered"

  if ! cmp -s "$rendered" "$FSTAB"; then
    if ! verify_output=$(findmnt --verify --tab-file "$rendered" 2>&1); then
      (( ! mounted_data )) || umount "$MOUNT_DATA"
      die "New fstab failed findmnt --verify; $FSTAB left unchanged:"$'\n'"$verify_output"
    fi
    if ! compgen -G "$FSTAB.pre-secondary-btrfs.*" >/dev/null; then
      backup=$(mktemp "$FSTAB.pre-secondary-btrfs.XXXXXX")
      cp -a "$FSTAB" "$backup"
      log_info "Backed up $FSTAB to $backup."
    fi
    staged=$(mktemp "${FSTAB%/*}/.fstab.eos-secondary.XXXXXX")
    if ! cp -a "$rendered" "$staged" \
      || ! chown root:root "$staged" \
      || ! chmod 0644 "$staged" \
      || ! mv -Tf -- "$staged" "$FSTAB"; then
      rm -f -- "$staged"
      return 1
    fi
  fi

  systemctl daemon-reload
  if ! findmnt -n --mountpoint "$MOUNT_SNAPSHOTS" >/dev/null 2>&1; then
    mount "$MOUNT_SNAPSHOTS"
  fi
  verify_secondary_mount "$MOUNT_DATA" /@data "$uuid" || die "Failed to verify $MOUNT_DATA mount."
  verify_secondary_mount "$MOUNT_SNAPSHOTS" /@snapshots "$uuid" || die "Failed to verify $MOUNT_SNAPSHOTS mount."

  if [[ -n "$target_user" ]] && id -u "$target_user" >/dev/null 2>&1; then
    local uid gid user_home
    uid=$(id -u "$target_user")
    gid=$(id -g "$target_user")
    chown "$uid:$gid" "$MOUNT_DATA" "$MOUNT_SNAPSHOTS"
    chmod 0755 "$MOUNT_DATA" "$MOUNT_SNAPSHOTS"
    user_home=$(getent passwd "$target_user" | cut -d: -f6)
    configure_user_links "$user_home" "$uid" "$gid"
  fi
}

main() {
  local do_format=0 do_force=0 explicit_disk=""
  while (( $# > 0 )); do
    case "$1" in
      --format) do_format=1; shift ;;
      --force) do_force=1; shift ;;
      -h|--help) usage ;;
      -*) usage ;;
      *)
        [[ -z "$explicit_disk" ]] || usage
        explicit_disk=$1
        shift
        ;;
    esac
  done
  (( ! do_force || do_format )) || die "--force requires --format."

  if [[ $EUID -ne 0 ]]; then
    local -a args=()
    (( do_format )) && args+=(--format)
    (( do_force )) && args+=(--force)
    [[ -n "$explicit_disk" ]] && args+=("$explicit_disk")
    exec sudo -- "$PREBOOT_DIR/${BASH_SOURCE[0]##*/}" "${args[@]}"
  fi

  require_commands awk blkid btrfs cmp findmnt getent id install ln lsblk mkfs.btrfs mount parted partprobe readlink systemctl udevadm umount
  SECONDARY_MOUNT_ROOT="/run"
  start_workspace secondary-btrfs
  trap cleanup_secondary_workspace EXIT

  install_nvme_udev_rules
  verify_nvme_power_settings /sys/bus/pci/devices

  local disk part target_user=${SUDO_USER:-}
  disk=$(resolve_target_disk "$explicit_disk")
  verify_disk_is_secondary "$disk"
  part=$(prepare_secondary_partition "$disk" "$do_format" "$do_force")

  ensure_subvolumes "$part"
  update_fstab_and_mount "$part" "$target_user"
  log_info "Secondary Btrfs drive ($part) is configured and mounted at $MOUNT_DATA."
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
