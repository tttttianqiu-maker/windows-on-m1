#!/bin/bash
# Run on the MacBook Air in macOS (WINSRC mounted). Stages a one-shot, read-only
# performance snapshot for the next Windows boot, or reads the last one (--read).
# The job (tools/j613/autoinstall/j613-perf-snapshot.cmd) schedules
# lib/j613-perf-run.ps1 4 minutes after boot: CPU clocks as Windows sees them,
# `winsat mem`, `winsat cpu -compression`, a one-thread copy benchmark ->
# WINSRC/j613-jobs/perf-snapshot.txt. Leave Windows running for 6 minutes.
# Why: Aurora measured ~21 GB/s CPU copy on J613 with the PMP halted and 67-92 GB/s
# with the PMP memory floor (docs/J613-GLASS-2026-12-07.md). If Windows lands near
# 21 GB/s, `j613 pmp on` is worth a run.
set -euo pipefail
READ_ONLY=0
for a in "$@"; do
    case "$a" in
        --read) READ_ONLY=1 ;;
        *) echo "unknown option $a" >&2; exit 2 ;;
    esac
done
die() { printf '\033[1;31mSTOP: %s\033[0m\n' "$*" >&2; exit 1; }
say() { printf '\033[1;36m==> %s\033[0m\n' "$*"; }
W=${J613_WINSRC:-/Volumes/WINSRC}
J=$W/j613-jobs
[ -d "$J" ] || die "WINSRC with j613-jobs not mounted at $W"

if [ -f "$J/perf-snapshot.txt" ]; then
    printf '\n\033[1;36m================ perf-snapshot.txt (%s)\033[0m\n' "$(date -r "$J/perf-snapshot.txt" '+%Y-%m-%d %H:%M')"
    tr -d '\r' < "$J/perf-snapshot.txt" | head -n 200
    mem=$(tr -d '\r' < "$J/perf-snapshot.txt" | sed -n 's/^WINSAT-MEM-MBPS //p' | tail -n 1)
    if [ -n "$mem" ]; then
        if [ "$mem" -lt 30000 ]; then
            say "winsat mem: $mem MB/s, near the no-floor 21 GB/s: a 'j613 pmp probe' then 'j613 pmp on' run is worth it"
        else
            say "winsat mem: $mem MB/s, well above 21 GB/s: the PMP memory floor is not the bottleneck"
        fi
    fi
else
    say "no perf-snapshot.txt on WINSRC yet"
fi
[ "$READ_ONLY" = 1 ] && exit 0

# The job files, from one reviewed commit (CRLF for cmd.exe and PowerShell)
PIN=565ababcc56183e62b3a1218708c407f95a76e48
RAW=https://raw.githubusercontent.com/tttttianqiu-maker/windows-on-m1/$PIN/tools/j613/autoinstall
mkdir -p "$J/lib"
fetch() { # $1 file, $2 destination
    curl -fsSL "$RAW/$1" -o "$2.tmp" || die "download of $1 failed"
    perl -pi -e 's/\r?\n/\r\n/' "$2.tmp"
    mv "$2.tmp" "$2"
}
fetch j613-perf-run.ps1 "$J/lib/j613-perf-run.ps1"
grep -q "J613 perf run" "$J/lib/j613-perf-run.ps1" || die "job download failed"
fetch j613-perf-snapshot.cmd "$J/j613-perf-snapshot.cmd"
grep -q "J613 perf snapshot" "$J/j613-perf-snapshot.cmd" || die "job download failed"
rm -f "$J/perf-snapshot.txt"
say "staged: the next Windows boot measures once (4 min after boot; leave Windows up 6 min)"
say "now: shut down, 'j613 again' on the Hackintosh, Air into proxy mode as usual; later: bash scripts/j613-perf.sh --read"
