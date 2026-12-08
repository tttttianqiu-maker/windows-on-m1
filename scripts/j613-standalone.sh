#!/bin/sh
# J613 standalone boot (Windows without the Hackintosh), from macOS ON THE AIR.
# docs/J613-STANDALONE.md, docs/J613-R4-standalone.md. Nothing here runs by itself:
# every change happens only when you type one of these commands.
#
#   sudo scripts/j613-standalone.sh install <build.tar.gz>  boot.bin of that build onto the
#                                     stub ESP (scripts/install-esp.sh: backup kept); no conf
#   sudo scripts/j613-standalone.sh on [key=value ...]      write m1n1/j613-standalone.conf:
#                                     standalone=on, trackpad=on only if m1n1/tpmtfw-j613.bin
#                                     is on the ESP; other switches from the example, or as given
#   sudo scripts/j613-standalone.sh off      remove the conf only (back to "Running proxy...")
#   sudo scripts/j613-standalone.sh status   what is on the ESP now (changes nothing)
#   sudo scripts/j613-standalone.sh log      print m1n1/j613-standalone.log (changes nothing)
#   sudo scripts/j613-standalone.sh restore  the original boot.bin back + remove the conf
#
# --disk diskXsY (before the command) names the ESP. Without it the one partition whose
# volume name is "EFI - WINDO" is used. Either way the partition must be an internal
# EFI/FAT partition named "EFI - WINDO" holding m1n1/boot.bin, or nothing is changed.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
INSTALL_ESP="$ROOT/scripts/install-esp.sh"
EXAMPLE="$ROOT/config/j613-standalone.conf.example"
BACKUP_DIR=/var/backups/m1n1-windows
VOLUME_NAME="EFI - WINDO"
CONF_REL=m1n1/j613-standalone.conf
LOG_REL=m1n1/j613-standalone.log
TPMTFW_REL=m1n1/tpmtfw-j613.bin

die() { printf 'STOP: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }

usage() {
    sed -n '5,14p' "$0" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

DISK=
if [ "${1:-}" = "--disk" ]; then
    DISK=${2:-}
    [ -n "$DISK" ] || usage
    shift 2
fi
ACTION=${1:-}
[ "$#" -gt 0 ] && shift
case "$ACTION" in
    install) [ "$#" -eq 1 ] || usage ;;
    on) ;;
    off|status|log|restore) [ "$#" -eq 0 ] || usage ;;
    *) usage ;;
esac

[ "$(id -u)" -eq 0 ] || die "run it with sudo (it mounts the ESP): sudo $0 $ACTION"
command -v diskutil >/dev/null 2>&1 || die "diskutil not found: run this in macOS on the Air"

# ---- the stub ESP ----

info_field() { # <disk> <field>: one value from `diskutil info`, trimmed
    diskutil info "$1" | sed -n "s/^ *$2: *//p" | sed 's/ *$//' | head -n 1
}

if [ -z "$DISK" ]; then
    FOUND=
    for d in $(diskutil list | grep -o 'disk[0-9][0-9]*s[0-9][0-9]*' | sort -u); do
        if [ "$(info_field "$d" "Volume Name")" = "$VOLUME_NAME" ]; then
            FOUND="$FOUND $d"
        fi
    done
    COUNT=$(echo $FOUND | wc -w | tr -d ' ')
    [ "$COUNT" -eq 1 ] || {
        diskutil list >&2
        die "expected exactly one partition named \"$VOLUME_NAME\", found $COUNT${FOUND:+:$FOUND}; give it with --disk diskXsY"
    }
    DISK=$(echo $FOUND)
fi
case "$DISK" in
    *[!a-zA-Z0-9]*|"") die "bad disk name '$DISK' (diskXsY)" ;;
    disk[0-9]*s[0-9]*) ;;
    *) die "bad disk name '$DISK' (diskXsY)" ;;
esac

check_esp() {
    name=$(info_field "$DISK" "Volume Name")
    ptype=$(info_field "$DISK" "Partition Type")
    bundle=$(info_field "$DISK" "Type (Bundle)")
    location=$(info_field "$DISK" "Device Location")
    [ "$name" = "$VOLUME_NAME" ] || die "$DISK is named \"$name\", not \"$VOLUME_NAME\": not the Windows stub's ESP"
    [ "$ptype" = "EFI" ] || die "$DISK partition type is \"$ptype\", not EFI"
    [ "$bundle" = "msdos" ] || die "$DISK file system is \"$bundle\", not FAT (msdos)"
    [ "$location" = "Internal" ] || [ "$(info_field "$DISK" "Internal")" = "Yes" ] ||
        die "$DISK is not on the internal disk (Device Location \"$location\")"
}
check_esp

WAS_MOUNTED=0
[ "$(info_field "$DISK" "Mounted")" = "Yes" ] && WAS_MOUNTED=1
MP=

mount_esp() { # rw|ro
    if [ "$(info_field "$DISK" "Mounted")" = "Yes" ] && [ "$1" = rw ] &&
        [ "$(info_field "$DISK" "Volume Read-Only")" = "Yes" ]; then
        diskutil unmount "$DISK" >/dev/null
    fi
    if [ "$(info_field "$DISK" "Mounted")" != "Yes" ]; then
        if [ "$1" = ro ]; then
            diskutil mount readOnly "$DISK" >/dev/null
        else
            diskutil mount "$DISK" >/dev/null
        fi
    fi
    MP=$(info_field "$DISK" "Mount Point")
    [ -n "$MP" ] && [ -d "$MP" ] || die "cannot find where $DISK is mounted"
    [ -f "$MP/m1n1/boot.bin" ] || die "$MP has no m1n1/boot.bin: not the Windows stub's ESP"
}

# Leave the ESP as it was found: unmounted again if this script mounted it.
finish() {
    if [ "$WAS_MOUNTED" = 0 ] && [ "$(info_field "$DISK" "Mounted")" = "Yes" ]; then
        sync
        diskutil unmount "$DISK" >/dev/null || say "note: could not unmount $DISK"
    fi
}

hash_file() { shasum -a 256 "$1" | awk '{print $1}'; }

backup_conf() { # keep the conf being replaced or removed, off the ESP
    if [ -f "$MP/$CONF_REL" ]; then
        mkdir -p "$BACKUP_DIR"
        cp "$MP/$CONF_REL" "$BACKUP_DIR/$DISK.j613-standalone.conf.prev"
        chmod 0600 "$BACKUP_DIR/$DISK.j613-standalone.conf.prev"
    fi
}

remove_conf() {
    if [ -f "$MP/$CONF_REL" ]; then
        backup_conf
        rm -f "$MP/$CONF_REL"
        say "removed $CONF_REL (copy: $BACKUP_DIR/$DISK.j613-standalone.conf.prev)"
    else
        say "no $CONF_REL on $DISK"
    fi
}

active_lines() { grep -v '^[[:space:]]*#' "$1" | grep -v '^[[:space:]]*$' || true; }

# ---- commands ----

case "$ACTION" in
install)
    TARBALL=$1
    [ -f "$TARBALL" ] || die "no such file: $TARBALL"
    LIST=$(tar -tzf "$TARBALL") || die "$TARBALL is not a .tar.gz"
    set -f # the names are data: no glob expansion
    for entry in $LIST; do
        case "$entry" in
            /*|*..*) die "$TARBALL has an unsafe path: $entry" ;;
            debug-uart|debug-uart/|debug-uart/[!/]*) ;;
            *) die "$TARBALL has an unexpected entry $entry (a j613 build has only debug-uart/)" ;;
        esac
    done
    set +f
    WORK=$(mktemp -d "${TMPDIR:-/tmp}/j613-standalone.XXXXXX")
    trap 'rm -rf "$WORK"' EXIT HUP INT TERM
    tar -xzf "$TARBALL" -C "$WORK"
    BUILD="$WORK/debug-uart"
    [ -z "$(find "$WORK" -type l)" ] || die "$TARBALL contains symbolic links"
    [ -f "$BUILD/boot.bin" ] || die "$TARBALL has no debug-uart/boot.bin"
    [ -f "$BUILD/MANIFEST.json" ] || die "$TARBALL has no debug-uart/MANIFEST.json"
    [ -f "$BUILD/SHA256SUMS" ] || die "$TARBALL has no debug-uart/SHA256SUMS"
    grep -q ' boot.bin$' "$BUILD/SHA256SUMS" || die "SHA256SUMS does not list boot.bin"
    (cd "$BUILD" && shasum -a 256 -c SHA256SUMS >/dev/null) || die "SHA256SUMS check failed"
    say "build OK: boot.bin $(hash_file "$BUILD/boot.bin")"
    # install-esp.sh validates the image and its MANIFEST.json, keeps the original
    # boot.bin once in $BACKUP_DIR and swaps the file atomically.
    sh "$INSTALL_ESP" install --disk "$DISK" --image "$BUILD/boot.bin"
    mount_esp ro
    if [ -f "$MP/$CONF_REL" ]; then
        say "the ESP has a $CONF_REL: the next boot uses it (sudo $0 status)"
    else
        say "no $CONF_REL: the Air still boots to \"Running proxy...\" as before."
        say "next: sudo $0 on"
    fi
    finish
    ;;
on)
    [ -f "$EXAMPLE" ] || die "missing $EXAMPLE"
    for kv in "$@"; do
        key=${kv%%=*}
        value=${kv#*=}
        [ "$key" != "$kv" ] && [ -n "$value" ] || die "'$kv' is not key=value"
        case "$key" in *[!a-z0-9_]*|"") die "bad key '$key'" ;; esac
        case "$value" in *[!A-Za-z0-9,:./+_-]*) die "bad value in '$kv'" ;; esac
        [ "$key" != standalone ] || die "standalone is always on here (use: $0 off)"
        grep -q "^$key=" "$EXAMPLE" || die "unknown switch '$key' (see $EXAMPLE)"
    done
    [ -f "$BACKUP_DIR/$DISK.boot.bin.original" ] ||
        die "no backup of the original boot.bin for $DISK: run 'sudo $0 install <build.tar.gz>' first"
    mount_esp rw
    trackpad=off
    [ -f "$MP/$TPMTFW_REL" ] && trackpad=on
    NEW="$MP/m1n1/.j613-standalone.conf.new.$$"
    trap 'rm -f "$NEW"' EXIT HUP INT TERM
    {
        echo "# Written by scripts/j613-standalone.sh on $(date '+%Y-%m-%d %H:%M'); edit with care."
        sed -e 's/^standalone=.*/standalone=on/' -e "s/^trackpad=.*/trackpad=$trackpad/" "$EXAMPLE"
    } >"$NEW"
    for kv in "$@"; do
        key=${kv%%=*}
        value=${kv#*=}
        sed "s|^$key=.*|$key=$value|" "$NEW" >"$NEW.2"
        mv -f "$NEW.2" "$NEW"
    done
    grep -q '^standalone=on$' "$NEW" || die "internal: the new conf does not say standalone=on"
    backup_conf
    mv -f "$NEW" "$MP/$CONF_REL"
    trap - EXIT HUP INT TERM
    say "wrote $CONF_REL on $DISK:"
    active_lines "$MP/$CONF_REL" | sed 's/^/  /'
    [ "$trackpad" = on ] || say "(trackpad=off: no $TPMTFW_REL on the ESP; keyboard only)"
    finish
    say "Shut down, unplug the Hackintosh, start \"Windows 11\" from the boot picker."
    say "Way back: boot picker -> macOS -> sudo $0 off"
    ;;
off)
    mount_esp rw
    remove_conf
    finish
    ;;
restore)
    sh "$INSTALL_ESP" restore --disk "$DISK"
    mount_esp rw
    remove_conf
    finish
    ;;
status)
    mount_esp ro
    say "ESP: $DISK \"$VOLUME_NAME\" at $MP"
    say "boot.bin: $(hash_file "$MP/m1n1/boot.bin")"
    if [ -f "$BACKUP_DIR/$DISK.boot.bin.original" ]; then
        if [ "$(hash_file "$BACKUP_DIR/$DISK.boot.bin.original")" = "$(hash_file "$MP/m1n1/boot.bin")" ]; then
            say "  = the original (backup in $BACKUP_DIR): no standalone build installed"
        else
            say "  installed by install-esp.sh (original kept in $BACKUP_DIR)"
        fi
    else
        say "  no backup in $BACKUP_DIR: never installed from this Mac"
    fi
    if [ -f "$MP/$CONF_REL" ]; then
        say "conf: $CONF_REL"
        active_lines "$MP/$CONF_REL" | sed 's/^/  /'
    else
        say "conf: none (boot.bin falls back to \"Running proxy...\")"
    fi
    for f in "$TPMTFW_REL" m1n1/wifi/firmware.cpio m1n1/wifi/networks.bin "$LOG_REL"; do
        if [ -f "$MP/$f" ]; then
            say "$f: $(wc -c <"$MP/$f" | tr -d ' ') bytes"
        else
            say "$f: none"
        fi
    done
    finish
    ;;
log)
    mount_esp ro
    if [ -f "$MP/$LOG_REL" ]; then
        cat "$MP/$LOG_REL"
    else
        say "no $LOG_REL on $DISK (written only with a valid conf and log=esp)"
    fi
    finish
    ;;
esac
