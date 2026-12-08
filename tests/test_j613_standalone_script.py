"""scripts/j613-standalone.sh: the one-command helper for macOS on the Air.

Every test runs a copy of the script in a temporary "repository" with a fake `diskutil`
(state in a JSON file, every call logged), a fake `id` (root or not), a fake
scripts/install-esp.sh and a temporary backup folder, so nothing touches a real disk.
The conf it writes is parsed with m1n1's own parser (hv_j613_config.c).
"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/j613-standalone.sh"
SRC = ROOT / "m1n1_windows/src"

FAKE_DISKUTIL = r'''#!/usr/bin/env python3
import json, os, sys
path = os.environ["FAKE_DU"]
st = json.load(open(path))
st["calls"].append(sys.argv[1:])
def save():
    json.dump(st, open(path, "w"))
args = sys.argv[1:]
if args[0] == "list":
    for name, d in st["disks"].items():
        print(f"   4:                        EFI {d['Volume Name']:<24} 524.3 MB   {name}")
    save(); sys.exit(0)
disk = args[-1]
d = st["disks"].get(disk)
if d is None:
    print(f"Could not find disk: {disk}", file=sys.stderr); save(); sys.exit(1)
if args[0] == "info":
    for k in ("Volume Name", "Partition Type", "Type (Bundle)", "Device Location"):
        if k in d:
            print(f"   {k}:{' ' * (26 - len(k))}{d[k]}")
    print(f"   Mounted:                   {'Yes' if d['mounted'] else 'No'}")
    if d["mounted"]:
        print(f"   Mount Point:               {d['mp']}")
        print(f"   Volume Read-Only:          {'Yes' if d['ro'] else 'No'}")
elif args[0] == "mount":
    if not d["mounted"]:
        d["mounted"], d["ro"] = True, args[1] == "readOnly"
elif args[0] == "unmount":
    d["mounted"] = False
save()
'''

FAKE_ID = '#!/bin/sh\necho "${FAKE_UID:-0}"\n'

FAKE_INSTALL_ESP = r'''#!/bin/sh
set -eu
echo "$*" >>"$FAKE_LOG"
ESP="$FAKE_ESP"
mkdir -p "$FAKE_BACKUPS"
case "$1" in
    install)
        [ -f "$FAKE_BACKUPS/$3.boot.bin.original" ] || cp "$ESP/m1n1/boot.bin" "$FAKE_BACKUPS/$3.boot.bin.original"
        cp "$5" "$ESP/m1n1/boot.bin" ;;
    restore)
        [ -f "$FAKE_BACKUPS/$3.boot.bin.original" ] || { echo "backup not found" >&2; exit 1; }
        cp "$FAKE_BACKUPS/$3.boot.bin.original" "$ESP/m1n1/boot.bin" ;;
esac
'''

HARNESS = r"""
#include <stdio.h>
#include "hv_j613_config.h"
int main(int argc, char **argv) {
    static char text[HV_J613_CONFIG_MAX_SIZE + 1];
    struct hv_j613_config c;
    FILE *f = fopen(argv[argc - 1], "rb");
    size_t n = fread(text, 1, sizeof(text), f);
    fclose(f);
    if (!hv_j613_config_parse(text, n, &c))
        return 2;
    printf("standalone=%d mtp=%d trackpad=%d screen=%d wifi=%u cpu=%u lid=%u unknown=%u\n",
           c.standalone, c.mtp, c.trackpad, c.screen, c.wifi, c.cpu, c.lid, c.unknown_keys);
    return 0;
}
"""


@pytest.fixture(scope="module")
def conf_parser(tmp_path_factory):
    if shutil.which("cc") is None:
        pytest.skip("no C compiler")
    d = tmp_path_factory.mktemp("parser")
    (d / "p.c").write_text(HARNESS)
    exe = d / "p"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(SRC),
                    str(d / "p.c"), str(SRC / "hv_j613_config.c"), str(SRC / "hv_j613_rtc.c"),
                    str(SRC / "hv_adt_edit.c"), "-o", str(exe)], check=True)
    return exe


def _exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Air:
    """A temporary repo + fake macOS tools + one stub ESP folder."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.repo = tmp / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        (self.repo / "config").mkdir()
        self.backups = tmp / "backups"
        text = SCRIPT.read_text()
        assert text.count("BACKUP_DIR=/var/backups/m1n1-windows\n") == 1
        _exe(self.repo / "scripts/j613-standalone.sh",
             text.replace("BACKUP_DIR=/var/backups/m1n1-windows\n", f"BACKUP_DIR={self.backups}\n"))
        _exe(self.repo / "scripts/install-esp.sh", FAKE_INSTALL_ESP)
        shutil.copy(ROOT / "config/j613-standalone.conf.example", self.repo / "config")
        self.bin = tmp / "bin"
        self.bin.mkdir()
        _exe(self.bin / "diskutil", FAKE_DISKUTIL)
        _exe(self.bin / "id", FAKE_ID)
        self.esp = tmp / "Volumes/EFI - WINDO"
        (self.esp / "m1n1").mkdir(parents=True)
        (self.esp / "m1n1/boot.bin").write_bytes(b"original stub boot.bin")
        self.log = tmp / "install-esp.log"
        self.state = tmp / "du.json"
        self.disks = {
            "disk0s4": {"Volume Name": "EFI - WINDO", "Partition Type": "EFI",
                        "Type (Bundle)": "msdos", "Device Location": "Internal",
                        "mounted": False, "ro": False, "mp": str(self.esp)},
            "disk0s2": {"Volume Name": "Macintosh HD", "Partition Type": "Apple_APFS",
                        "Type (Bundle)": "apfs", "Device Location": "Internal",
                        "mounted": True, "ro": False, "mp": str(tmp / "Volumes/mac")},
        }
        self.save()

    def save(self):
        self.state.write_text(json.dumps({"disks": self.disks, "calls": []}))

    def du(self):
        return json.loads(self.state.read_text())

    def run(self, *args, uid=0):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", FAKE_DU=str(self.state),
                   FAKE_UID=str(uid), FAKE_LOG=str(self.log), FAKE_ESP=str(self.esp),
                   FAKE_BACKUPS=str(self.backups), TMPDIR=str(self.tmp))
        return subprocess.run(["sh", str(self.repo / "scripts/j613-standalone.sh"), *args],
                              env=env, capture_output=True, text=True, cwd=self.tmp)

    def conf(self):
        return self.esp / "m1n1/j613-standalone.conf"

    def build(self, name="j613-58.tar.gz", corrupt=False, extra=None, drop=None, boot=b"BOOT58"):
        files = {"boot.bin": boot, "m1n1.macho": b"m1n1", "J613_EFI.fd": b"mu",
                 "MANIFEST.json": b"{}"}
        sums = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\n" for n, d in files.items()
                       if n != "MANIFEST.json")
        if corrupt:
            files["boot.bin"] = b"changed after hashing"
        files["SHA256SUMS"] = sums.encode()
        if drop:
            del files[drop]
        path = self.tmp / name
        with tarfile.open(path, "w:gz") as tar:
            for n, data in list(files.items()) + list((extra or {}).items()):
                info = tarfile.TarInfo(n if n.startswith(("/", "..")) or "/" in n
                                       else f"debug-uart/{n}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return path


@pytest.fixture
def air(tmp_path):
    if shutil.which("shasum") is None:
        pytest.skip("no shasum")
    return Air(tmp_path)


def _parse(parser, path):
    res = subprocess.run([str(parser), str(path)], capture_output=True, text=True)
    assert res.returncode == 0, path.read_text()
    return dict(kv.split("=") for kv in res.stdout.split())


def test_status_finds_the_esp_by_name_and_changes_nothing(air):
    res = air.run("status")
    assert res.returncode == 0, res.stderr
    assert "ESP: disk0s4" in res.stdout and "conf: none" in res.stdout
    assert "never installed" in res.stdout
    du = air.du()
    assert ["mount", "readOnly", "disk0s4"] in du["calls"]
    assert not du["disks"]["disk0s4"]["mounted"]  # unmounted again, as found
    assert not any(c[0] == "mount" and c[-1] != "disk0s4" for c in du["calls"])
    assert not air.log.exists() and not air.conf().exists()


@pytest.mark.parametrize("change,message", [
    ({"Volume Name": "EFI - MACOS"}, "expected exactly one partition"),
    ({"Partition Type": "Microsoft Basic Data"}, "not EFI"),
    ({"Type (Bundle)": "exfat"}, "not FAT"),
    ({"Device Location": "External"}, "not on the internal disk"),
])
def test_refuses_a_partition_that_is_not_the_stub_esp(air, change, message):
    air.disks["disk0s4"].update(change)
    air.save()
    res = air.run("status")
    assert res.returncode != 0 and message in res.stderr
    assert not any(c[0] == "mount" for c in air.du()["calls"])


def test_refuses_two_candidates_and_a_named_wrong_disk(air):
    air.disks["disk4s1"] = dict(air.disks["disk0s4"], **{"Device Location": "External"})
    air.save()
    res = air.run("status")
    assert res.returncode != 0 and "found 2" in res.stderr
    res = air.run("--disk", "disk0s2", "off")
    assert res.returncode != 0 and "not the Windows stub's ESP" in res.stderr
    res = air.run("--disk", "disk0s4;rm", "off")
    assert res.returncode != 0 and "bad disk name" in res.stderr
    res = air.run("--disk", "disk0s4", "status")  # named explicitly: fine
    assert res.returncode == 0, res.stderr


def test_refuses_without_boot_bin_root_or_a_known_command(air):
    assert air.run("status", uid=501).returncode != 0
    assert "sudo" in air.run("status", uid=501).stderr
    assert air.run("frobnicate").returncode == 2
    assert air.run("off", "extra").returncode == 2
    (air.esp / "m1n1/boot.bin").unlink()
    res = air.run("off")
    assert res.returncode != 0 and "no m1n1/boot.bin" in res.stderr


def test_install_checks_the_build_then_calls_install_esp(air):
    res = air.run("install", str(air.build()))
    assert res.returncode == 0, res.stderr
    args = air.log.read_text().split()
    assert args[:3] == ["install", "--disk", "disk0s4"] and args[3] == "--image"
    assert args[4].endswith("/debug-uart/boot.bin")
    assert (air.esp / "m1n1/boot.bin").read_bytes() == b"BOOT58"
    assert (air.backups / "disk0s4.boot.bin.original").read_bytes() == b"original stub boot.bin"
    assert not air.conf().exists()  # install never turns standalone on
    assert "next: sudo" in res.stdout
    assert not air.du()["disks"]["disk0s4"]["mounted"]
    assert not list(air.tmp.glob("j613-standalone.*"))  # the unpacked build is gone


@pytest.mark.parametrize("kwargs,message", [
    ({"corrupt": True}, "SHA256SUMS check failed"),
    ({"drop": "boot.bin"}, "no debug-uart/boot.bin"),
    ({"drop": "SHA256SUMS"}, "no debug-uart/SHA256SUMS"),
    ({"extra": {"../evil": b"x"}}, "unsafe path"),
    ({"extra": {"other/file": b"x"}}, "unexpected entry"),
])
def test_install_refuses_a_bad_build(air, kwargs, message):
    res = air.run("install", str(air.build(**kwargs)))
    assert res.returncode != 0 and message in res.stderr, res.stderr
    assert not air.log.exists()
    assert (air.esp / "m1n1/boot.bin").read_bytes() == b"original stub boot.bin"
    assert air.run("install", str(air.tmp / "missing.tar.gz")).returncode != 0


def test_on_needs_install_first(air):
    res = air.run("on")
    assert res.returncode != 0 and "install" in res.stderr
    assert not air.conf().exists()


def test_on_writes_a_conf_m1n1_accepts(air, conf_parser):
    assert air.run("install", str(air.build())).returncode == 0
    res = air.run("on")
    assert res.returncode == 0, res.stderr
    got = _parse(conf_parser, air.conf())
    assert got == {"standalone": "1", "mtp": "1", "trackpad": "0", "screen": "1", "wifi": "0",
                   "cpu": "0", "lid": "0", "unknown": "0"}
    assert "trackpad=off" in res.stdout
    assert not air.du()["disks"]["disk0s4"]["mounted"]
    assert not list((air.esp / "m1n1").glob(".j613-standalone.conf.new*"))
    # with the trackpad firmware on the ESP, the trackpad is on
    (air.esp / "m1n1/tpmtfw-j613.bin").write_bytes(b"HIDF")
    assert air.run("on").returncode == 0
    assert _parse(conf_parser, air.conf())["trackpad"] == "1"
    # the replaced conf is kept off the ESP
    assert (air.backups / "disk0s4.j613-standalone.conf.prev").exists()


def test_on_takes_switches_and_refuses_unknown_ones(air, conf_parser):
    assert air.run("install", str(air.build())).returncode == 0
    res = air.run("on", "mtp=off", "wifi=boot", "cpu=auto", "lid=poll")
    assert res.returncode == 0, res.stderr
    got = _parse(conf_parser, air.conf())
    assert (got["mtp"], got["wifi"], got["cpu"], got["lid"]) == ("0", "2", "2", "2")
    before = air.conf().read_text()
    for bad in ("bogus=on", "standalone=off", "mtp", "mtp=", "mtp=o n", "mtp=$(reboot)",
                "wifi=on;x", "MTP=off"):
        res = air.run("on", bad)
        assert res.returncode != 0, bad
        assert air.conf().read_text() == before, bad


def test_on_remounts_a_read_only_esp(air):
    assert air.run("install", str(air.build())).returncode == 0
    air.disks["disk0s4"].update(mounted=True, ro=True)
    st = air.du()
    st["disks"]["disk0s4"].update(mounted=True, ro=True)
    air.state.write_text(json.dumps(st))
    res = air.run("on")
    assert res.returncode == 0, res.stderr
    calls = air.du()["calls"]
    assert ["unmount", "disk0s4"] in calls and ["mount", "disk0s4"] in calls
    assert air.du()["disks"]["disk0s4"]["mounted"]  # it was mounted before: left mounted


def test_off_removes_only_the_conf(air):
    assert air.run("install", str(air.build())).returncode == 0
    assert air.run("on").returncode == 0
    log_before = air.log.read_text()
    res = air.run("off")
    assert res.returncode == 0, res.stderr
    assert not air.conf().exists()
    assert (air.esp / "m1n1/boot.bin").read_bytes() == b"BOOT58"
    assert air.log.read_text() == log_before  # install-esp.sh not called
    assert "no m1n1/j613-standalone.conf" in air.run("off").stdout


def test_restore_puts_the_original_back_and_removes_the_conf(air):
    assert air.run("install", str(air.build())).returncode == 0
    assert air.run("on").returncode == 0
    res = air.run("restore")
    assert res.returncode == 0, res.stderr
    assert air.log.read_text().splitlines()[-1] == "restore --disk disk0s4"
    assert (air.esp / "m1n1/boot.bin").read_bytes() == b"original stub boot.bin"
    assert not air.conf().exists()


def test_log_prints_the_esp_log_read_only(air):
    res = air.run("log")
    assert res.returncode == 0 and "no m1n1/j613-standalone.log" in res.stdout
    (air.esp / "m1n1/j613-standalone.log").write_text("m1n1 log\nprevious boot: none\n")
    res = air.run("log")
    assert res.returncode == 0 and "previous boot: none" in res.stdout
    assert all(c[0] != "mount" or c[1] == "readOnly" for c in air.du()["calls"])


def test_status_reports_what_is_installed(air):
    assert air.run("install", str(air.build())).returncode == 0
    assert air.run("on", "wifi=probe").returncode == 0
    res = air.run("status")
    assert res.returncode == 0, res.stderr
    assert "installed by install-esp.sh" in res.stdout
    assert "  standalone=on" in res.stdout and "  wifi=probe" in res.stdout
    assert "m1n1/tpmtfw-j613.bin: none" in res.stdout


def test_script_only_runs_when_invoked():
    """Nothing installs a launch agent, cron job or boot hook: every change is a command."""
    text = SCRIPT.read_text()
    for word in ("launchctl", "LaunchAgents", "LaunchDaemons", "crontab", "bless", "nvram",
                 "gpt ", "newfs", "diskutil erase", "diskutil partition"):
        assert word not in text, word
