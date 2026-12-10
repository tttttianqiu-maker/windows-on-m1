#!/bin/sh
# j613 doctor: everything that can go wrong before a run, one [ok]/[FAIL] line each.
# Every [FAIL] is followed by the one command that fixes it. Read-only, except a
# `git fetch` to compare with origin (J613_DOCTOR_OFFLINE=1 skips it).
# Exit status: 0 when nothing failed, 1 otherwise.
cd "$(dirname "$0")/.." || exit 1

FAILS=0
ok()   { printf '  [ok]   %s\n' "$*"; }
info() { printf '  [..]   %s\n' "$*"; }
fail() { printf '  [FAIL] %s\n' "$1"; printf '         fix: %s\n' "$2"; FAILS=$((FAILS + 1)); }

PY=proxyenv/bin/python; [ -x "$PY" ] || PY=python3

echo "== j613 doctor ($(date '+%Y-%m-%d %H:%M'))"

# --- watcher -------------------------------------------------------------------
if pgrep -f j613-autorun.sh >/dev/null 2>&1; then ok "watcher running"
else fail "watcher not running (nothing starts the next build)" "j613 watch   (in its own terminal window)"; fi

# --- newest build --------------------------------------------------------------
B=$(ls -t "$HOME"/Downloads/j613-*.tar.gz 2>/dev/null | grep -v -E '/j613-(wifi-fw-|(report|probe)-[0-9]{8}-[0-9]{6})' | head -n 1)
if [ -z "$B" ]; then
    fail "no build in ~/Downloads (j613-*.tar.gz)" "j613 build <name>   (or download the build tarball)"
else
    T=$(mktemp -d)
    # check a private copy, like j613-run.sh: the download may still be growing
    if cp "$B" "$T/build.tar.gz" 2>/dev/null && tar -xzf "$T/build.tar.gz" -C "$T" 2>/dev/null &&
       [ -f "$T/debug-uart/SHA256SUMS" ] && (cd "$T/debug-uart" && shasum -a 256 -c SHA256SUMS >/dev/null 2>&1); then
        SUM=$(shasum -a 256 "$T/build.tar.gz" | cut -c1-64)
        M=$("$PY" -c 'import json,sys;m=json.load(open(sys.argv[1]));c=m.get("m1n1_windows_commit","");print("m1n1 %s mu %s%s"%(c[:7],m.get("mu_commit","")[:7]," dirty" if m.get("source_dirty") else "")) if c else None' \
            "$T/debug-uart/MANIFEST.json" 2>/dev/null)
        ok "next build $(basename "$B") checksums match${M:+ ($M)}"
        if [ "$SUM" = "$(cat runs/.rejected-tarball 2>/dev/null)" ]; then
            fail "the watcher gave up on $(basename "$B") (it did not install or start last time)" "j613 again   (after the Air shows 'Running proxy...')"
        elif [ "$SUM" = "$(cat runs/.installed-tarball 2>/dev/null)" ]; then
            info "already installed (the watcher re-runs it only on: j613 again)"
        fi
    else
        fail "$(basename "$B") is broken or not a j613 build (checksum mismatch, or no debug-uart/SHA256SUMS)" \
             "rm \"$B\"   (then build or download it again)"
    fi
    rm -rf "$T"
fi

# --- firmware files ------------------------------------------------------------
if [ -e firmware/tpmtfw-j613.bin ]; then ok "trackpad firmware present"
elif [ -e firmware/tpmtfw-j613.bin.off ]; then info "trackpad firmware renamed off (trackpad off; on: mv firmware/tpmtfw-j613.bin.off firmware/tpmtfw-j613.bin)"
else info "no trackpad firmware (trackpad off; j613 fw installs ~/Downloads/tpmtfw-j613.bin)"; fi
if [ -e firmware/wifi-boot ] || [ -e firmware/wifi-probe ]; then
    if [ -e firmware/wifi-boot ] && ! ls -d firmware/wifi/C-* >/dev/null 2>&1; then
        fail "Wi-Fi boot is on but firmware/wifi has no firmware" "j613 wififw   (or: j613 wifi off)"
    elif [ -e firmware/wifi-boot ]; then
        ok "Wi-Fi firmware present ($(ls -d firmware/wifi/C-* | wc -l | tr -d ' ') macOS folder(s))"
    fi
fi

# --- switches ------------------------------------------------------------------
SW=""
[ -e firmware/no-mtp ] && SW="$SW mtp=off" || SW="$SW mtp=on"
[ -e firmware/screen-on ] && SW="$SW screen=on"
[ -e firmware/usb-reset ] && SW="$SW usb=reset"
[ -e firmware/battery ] && SW="$SW battery=on"
[ -e firmware/kbdlight ] && SW="$SW kbdlight=$(cat firmware/kbdlight 2>/dev/null)"
[ -e firmware/lid ] && SW="$SW lid=$(cat firmware/lid 2>/dev/null)"
[ -e firmware/clock ] && SW="$SW clock=$(cat firmware/clock 2>/dev/null)"
[ -e firmware/sensors ] && SW="$SW sensors=on"
[ -e firmware/display-notch ] && SW="$SW display-notch=on"
[ -e firmware/display-probe ] && SW="$SW display-probe=on"
[ -e firmware/gpu-probe ] && SW="$SW gpu-probe=on"
[ -e firmware/poweroff ] && SW="$SW poweroff=on"
[ -e firmware/m3-tune ] && SW="$SW m3=$(cat firmware/m3-tune 2>/dev/null)"
[ -e firmware/usbio ] && SW="$SW usbio=$(cat firmware/usbio 2>/dev/null | tr ' ' +)"
[ -e firmware/pmp ] && SW="$SW pmp=$(cat firmware/pmp 2>/dev/null)"
[ -e firmware/cpu ] && SW="$SW cpu=$(cat firmware/cpu 2>/dev/null)"
if [ -e firmware/wifi-boot ]; then SW="$SW wifi=boot"; elif [ -e firmware/wifi-probe ]; then SW="$SW wifi=probe"; fi
[ -e firmware/wifi-boot ] && [ -e firmware/wifi-probe ] &&
    fail "both Wi-Fi switches set (wifi-boot and wifi-probe)" "j613 wifi boot   (or: j613 wifi probe)"
if [ -e firmware/lid ]; then
    case "$(cat firmware/lid 2>/dev/null)" in
        on|poll|"") ;;
        *) fail "firmware/lid is not on or poll" "j613 lid on   (or: j613 lid off)" ;;
    esac
fi
if [ -e firmware/kbdlight ]; then
    case "$(cat firmware/kbdlight 2>/dev/null)" in
        [0-8]) ;;
        *) fail "firmware/kbdlight is not a level 0..8" "j613 kbdlight on 3   (or: j613 kbdlight off)" ;;
    esac
fi
info "switches:$SW"

# --- the Air -------------------------------------------------------------------
N=$(ls ${J613_TEST_DEVGLOB:-/dev/cu.usbmodem*} 2>/dev/null | grep -c usbmodem)
if [ "$N" -ge 2 ]; then ok "Air connected ($N /dev/cu.usbmodem* devices)"
elif [ "$N" = 1 ]; then fail "only one /dev/cu.usbmodem* (need proxy + vuart)" "unplug all, cable in the Air's usb-drd0 port, cold-boot it -> Windows 11"
else fail "Air not at 'Running proxy...' (no /dev/cu.usbmodem*)" "cold-boot the Air: hold power 10 s, then hold power -> Windows 11"; fi

# --- repository ----------------------------------------------------------------
if git rev-parse --git-dir >/dev/null 2>&1; then
    BR=$(git rev-parse --abbrev-ref HEAD 2>/dev/null)
    if [ -z "${J613_DOCTOR_OFFLINE:-}" ]; then
        GIT_TERMINAL_PROMPT=0 GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=8" \
            git fetch -q 2>/dev/null || info "git fetch failed (offline?): comparing with the last fetch"
    fi
    if git rev-parse -q --verify '@{u}' >/dev/null 2>&1; then
        BEHIND=$(git rev-list --count 'HEAD..@{u}' 2>/dev/null)
        if [ "${BEHIND:-0}" -gt 0 ]; then fail "repo $BEHIND commit(s) behind origin ($BR)" "j613 pull"
        else ok "repo up to date with origin ($BR $(git rev-parse --short HEAD))"; fi
    else
        info "branch $BR has no upstream: not compared with origin"
    fi
    if git submodule status 2>/dev/null | grep -q '^[-+U]'; then
        fail "submodules not at the commits this checkout records" "git submodule update --init"
    fi
else
    info "not a git checkout: repo not compared with origin"
fi

# --- python --------------------------------------------------------------------
if "$PY" -c 'import serial, construct' >/dev/null 2>&1; then ok "python deps ($PY: pyserial, construct)"
elif [ "$PY" = python3 ]; then fail "no proxyenv/ (python venv with pyserial + construct)" "python3 -m venv proxyenv && proxyenv/bin/pip install -r m1n1_windows/requirements.txt"
else fail "pyserial/construct missing in proxyenv" "proxyenv/bin/pip install -r m1n1_windows/requirements.txt"; fi

# --- disk space ----------------------------------------------------------------
MIN=${J613_DOCTOR_MIN_FREE_MB:-2048}
FREE=$(df -Pk . 2>/dev/null | awk 'NR == 2 { print int($4 / 1024) }')
if [ -z "$FREE" ]; then info "free disk space unknown"
elif [ "$FREE" -ge "$MIN" ]; then ok "disk space: $FREE MB free"
else fail "only $FREE MB free (a run writes hv.log, screens and logs; want $MIN MB)" "ls runs   (then rm -rf the oldest runs/<time> folders)"; fi

# --- the last run (a report on the past run, not a setup check: never counted) --
if [ -f hv.log ]; then
    V=$(sh scripts/j613-input.sh hv.log 2>/dev/null)
    NF=$(echo "$V" | grep -c '\[FAIL\]')
    F1=$(echo "$V" | grep '\[FAIL\]' | head -n 1 | sed 's/^ *\[FAIL\] *//')
    if [ "$NF" -gt 0 ]; then info "last run (hv.log): $NF [FAIL] in the verdict, first: $F1"
                             info "  details: j613 input   send it all to Claude: j613 collect"
    else ok "last run (hv.log): no [FAIL] in the keyboard/trackpad verdict"; fi
else
    info "no hv.log yet (no run so far)"
fi

echo "--"
if [ "$FAILS" = 0 ]; then echo "all checks passed"; exit 0; fi
echo "$FAILS check(s) failed: run the fix under each [FAIL], then j613 doctor again"
exit 1
