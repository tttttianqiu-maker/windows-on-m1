#!/usr/bin/env python3
"""j613 triage: a short, ordered fix list from one run's report.

Reads a `j613 collect` report (~/Desktop/j613-report-*.tar.gz), its unpacked folder, a
runs/<time>/ folder or a single log file (hv.log, input.txt, summary.txt), matches it
against the rule catalogue below and prints:

    line 1     the overall verdict ("2 problems, 1 warning")
    problems   crash/SError first, then boot stages, then the subsystems
    warnings   the same order
    ok         the stages that passed, in one line
    switches   what was on (status at collect time, and what hv.log shows the run used)
    next       what to run next, deduplicated

`--json` prints the same as one JSON object for the next Claude session.

The catalogue is data: one entry per known log line or failure. Each entry cites the
source line that prints its log line (`src`), and carries one example line (`ex`);
tests/test_j613_triage.py checks that the cited file still holds a string that can print
the example and that the pattern matches it, so the catalogue cannot drift silently.

Never printed: Wi-Fi network names and anything after "password" (the collect report
already cuts them; this tool is defensive anyway: Wi-Fi rules show no log text at all,
and every log text it shows goes through clean()).

Python 3.9+, standard library only. Read-only: nothing on disk is changed.
"""
import argparse
import json
import os
import re
import sys
import tarfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
M = "m1n1_windows/src/"
SEND = "send the report to Claude"

# verdicts, in output order
FAIL, WARN, OK, INFO = "fail", "warn", "ok", "info"
# subsystem -> priority group (0 crash, 1 boot stages, 2 subsystems)
GROUP = {"crash": 0, "host": 0, "boot": 1, "disk": 1}


def R(id, sub, verdict, pattern, msg, nxt="", src="", ex="", part="hv", kind="match",
      when=None, when_src="", when_ex="", unless=None, min_count=0, show=True,
      src_kind="literal", each=False):
    """One catalogue entry.

    kind "match":  fires when `pattern` is in the part (and `when` too, if given).
    kind "expect": fires when `when` is in the part (or, without `when`, the part has
                   any text) and `pattern` is not.
    kind "min":    fires when `pattern` is there, but fewer than `min_count` times.
    `unless`: the rule stays quiet when this is in the part.
    `nxt`: a string, or [(regex or None, string), ...]: the first whose regex is in
           hv.log (None always matches) is the next step.
    `msg` may use {1}, {2}: the first match's groups (shown through clean()).
    `show`: False = never show log text for this rule (Wi-Fi: network names).
    `src_kind` "pattern": the cited line is itself a grep pattern holding `ex`'s key text.
    `each`: one finding per match (at most 6), not one per rule.
    """
    return dict(id=id, sub=sub, verdict=verdict, pattern=pattern, msg=msg, next=nxt,
                src=src, ex=ex, part=part, kind=kind, when=when, when_src=when_src,
                when_ex=when_ex, unless=unless, min_count=min_count, show=show,
                src_kind=src_kind, each=each)


TP_OFF = "mv firmware/tpmtfw-j613.bin firmware/tpmtfw-j613.bin.off; j613 again"
# a crash explains every later stage that never came: expectations stay quiet after one
CRASHED = (r"Exception: SError|Unhandled exception, rebooting|HV BUGCHECK|"
           r"Guest exception not handled|HV STUCK: pc=")
CRASH_NEXT = [(r"J613 trackpad firmware staged", "j613 mtp off; " + TP_OFF + "; " + SEND),
              (r"dchid: AVHD device at", "j613 mtp off; j613 again; " + SEND),
              (None, SEND)]

# ---------------------------------------------------------------------------------------
# The catalogue. `src` = the line that prints it (file:line from the repo root).
# ---------------------------------------------------------------------------------------
RULES = [
    # --- crash: m1n1 or Windows stopped ---------------------------------------------------
    R("serror", "crash", FAIL, r"Exception: SError",
      "SError (CPU memory/bus error): m1n1 stopped", CRASH_NEXT,
      M + "exception.c:491", "Exception: SError"),
    R("serror-tz", "crash", FAIL, r"L2C_ERR_ADR is inside TZ carveout",
      "the SError address is inside a TrustZone carveout (MCC unmap missed it)", SEND,
      M + "exception.c:239", "L2C_ERR_ADR is inside TZ carveout 0x103fbb00000..0x103fc000000"),
    R("serror-above", "crash", FAIL, r"L2C_ERR_ADR is 0x[0-9a-f]+ above usable RAM",
      "the SError address is above usable RAM (carveout area)", SEND,
      M + "exception.c:246",
      "L2C_ERR_ADR is 0x1000 above usable RAM (carveout area, 2 TZ regions unmapped)"),
    R("m1n1-exc", "crash", FAIL, r"Unhandled exception, rebooting",
      "m1n1 itself crashed and rebooted the Air", CRASH_NEXT,
      M + "exception.c:370", "Unhandled exception, rebooting..."),
    R("guest-exc", "crash", FAIL, r"Guest exception not handled, rebooting",
      "a Windows exception reached m1n1 unhandled; the Air rebooted", SEND,
      M + "hv_exc.c:302", "Guest exception not handled, rebooting."),
    R("hv-unhandled", "crash", FAIL, r"HV UNHANDLED SYNC:",
      "Windows hit a trap m1n1 cannot emulate (HV UNHANDLED SYNC)", SEND,
      M + "hv_exc.c:1990",
      "HV UNHANDLED SYNC: cpu=0 ec=0x18 elr=0xfffff80000001000 esr=0x62000000 far=0x0"
      " afsr1=0x0 spsr=0x3c5 x0=0x1 x1=0x2 x18=0x3 sp1=0x4"),
    R("bugcheck", "crash", FAIL, r"HV BUGCHECK: .*?code=(0x[0-9a-f]+)",
      "Windows blue-screened, stop code {1}", CRASH_NEXT,
      M + "hv.c:1010",
      "HV BUGCHECK: seen_by_cpu=2 code=0xa P1=0x0 P2=0x2 P3=0x0 P4=0xfffff80000001000"),
    R("stuck", "crash", FAIL, r"HV STUCK: pc=",
      "Windows hung: the m1n1 watchdog caught a stuck CPU", SEND,
      M + "hv.c:1401", "HV STUCK: pc=0xfffff80000001000 code=d503207f f1lr=0x0 olr=0x0 "
      "opc=0x0 far=0x0"),
    R("iop-crash", "crash", FAIL, r"rtkit\(([^)]*)\): IOP crashed",
      "coprocessor firmware crashed ({1})", SEND,
      M + "rtkit.c:405", "rtkit(mtp): IOP crashed!"),
    R("iop-boot-timeout", "crash", FAIL,
      r"rtkit\(([^)]*)\): IOP did not report power on within (\d+) ms",
      "coprocessor {1} never reported power-on ({2} ms); it may still run: its buffers are kept",
      "cold-boot the Air (hold power 10 s), then j613 again; " + SEND,
      M + "rtkit.c:729",
      "rtkit(mtp): IOP did not report power on within 10000 ms (state 0x20)"),
    R("unmapped-ipa", "crash", WARN, r"HV: Unmapped IPA 0x",
      "Windows touched addresses m1n1 does not map", SEND,
      M + "hv_vm.c:1197", "HV: Unmapped IPA 0x5300001000"),
    R("data-abort", "crash", WARN, r"HV: Data abort on mapped page",
      "data abort on a mapped page (m1n1 mapping bug)", SEND,
      M + "hv_vm.c:1202", "HV: Data abort on mapped page (0x1000 -> 0x2000)"),
    R("py-traceback", "host", FAIL, r"Traceback \(most recent call last\)",
      "the host script (run_uefi.py) crashed with a Python error",
      "j613 doctor; " + SEND, "logview.py:78", "Traceback (most recent call last):",
      src_kind="pattern"),
    R("uart-timeout", "host", FAIL, r"UartTimeout|Reconnection timed out",
      "the USB link to the Air was lost (proxy timed out)",
      "check the cable (usb-drd0 port); cold-boot the Air; j613 again",
      M[:-4] + "proxyclient/m1n1/proxy.py:375", "m1n1.proxy.UartTimeout: Reconnection timed out"),
    R("run-chainload", "crash", FAIL, r"status: chainload failed",
      "the new m1n1 reset the Air during chainload", "j613 go <older build>; " + SEND,
      "scripts/j613-run.sh:123", "status: chainload failed: the new m1n1 reset the Air "
      "(photo of the Air screen helps)", part="summary"),
    R("run-came-back", "crash", FAIL, r"chainload: target came back as m1n1",
      "chainload came back as the old m1n1 (the new one did not start)",
      "j613 go <older build>; " + SEND, "scripts/run-assisted.sh:161",
      "chainload: target came back as m1n1 'abc', expected 'def'.", part="console"),
    R("run-exited", "crash", FAIL, r"status: runner exited",
      "the run ended early: the Air crashed, rebooted or disconnected", CRASH_NEXT,
      "scripts/j613-run.sh:125",
      "status: runner exited (Air crashed, rebooted or disconnected)", part="summary"),
    R("run-faultloop", "crash", FAIL, r"status: guest stuck in a fault loop",
      "Windows was stuck in a fault loop; the run was stopped", SEND,
      "scripts/j613-run.sh:129", "status: guest stuck in a fault loop (51 unhandled "
      "accesses); runner stopped", part="summary"),
    R("run-idle", "boot", WARN, r"status: hv\.log idle for 3 minutes",
      "hv.log went quiet for 3 minutes (a hang, or Windows waiting at a prompt)",
      "look at screen.png in the report; " + SEND, "scripts/j613-run.sh:134",
      "status: hv.log idle for 3 minutes at 4000 lines (hang, or waiting for input; run "
      "left alive)", part="summary"),
    R("run-timelimit", "boot", OK, r"status: time limit reached",
      "the run was still going at the end of the watch window", "",
      "scripts/j613-run.sh:118", "status: time limit reached (still running)",
      part="summary"),

    # --- boot stages --------------------------------------------------------------------
    R("poweroff-failed", "boot", WARN, r"poweroff: failed at (.+?) \(soft failures",
      "Windows Shut down could not power the Air off (failed at {1}); it rebooted instead",
      "j613 poweroff off; " + SEND,
      M + "hv_poweroff.c:92",
      "poweroff: failed at PMU shutdown_flag write (soft failures 0x0, shutdown_flag 0x00 -> 0x00)"),
    R("mem-size-fallback", "boot", WARN, r"Correcting mem_size_actual to (0x[0-9a-f]+)",
      "iBoot passed mem_size_actual 0; m1n1 took DRAM size {1} from the ADT (startup.c)", SEND,
      M + "startup.c:168", "Correcting mem_size_actual to 0x400000000"),
    R("cpufreq-preflight", "boot", FAIL, r"CPU frequency preflight failed",
      "CPU clock preflight failed: the guest was not started", "j613 cpu off; j613 again",
      "run_uefi.py:171", "RuntimeError: CPU frequency preflight failed: cpufreq_init=-1"),
    R("preflight", "boot", OK, r"preflight validation\s*: OK", "host preflight OK", "",
      "run_uefi.py:127", "preflight validation      : OK"),
    R("started", "boot", OK, r"Starting guest\.\.\.", "guest started", "",
      "run_uefi.py:768", "Starting guest..."),
    R("no-start", "boot", FAIL, r"Starting guest\.\.\.",
      "run_uefi.py never started the guest (it stopped during setup)",
      "j613 hv (the last lines say why); " + SEND, "run_uefi.py:768", "Starting guest...",
      kind="expect", unless=r"Traceback \(most recent call last\)|UartTimeout"),
    R("smp", "boot", OK, r"HV: Entering guest secondary \d+",
      "Windows started the other CPU cores", "", M + "hv.c:700",
      "HV: Entering guest secondary 1 at 0x1000"),
    R("no-smp", "boot", FAIL, r"HV: Entering guest secondary \d+",
      "Windows never started its other cores: stopped in UEFI (Mu), the boot manager or "
      "early kernel", "look at screen.png in the report; " + SEND, M + "hv.c:700",
      "HV: Entering guest secondary 1 at 0x1000", kind="expect",
      when=r"Starting guest\.\.\.", when_src="run_uefi.py:768", when_ex="Starting guest...",
      unless=CRASHED),
    R("few-cores", "boot", INFO, r"HV: Entering guest secondary \d+",
      "Windows started fewer than 7 secondary cores (M3 has 8; unverified on J613)", "",
      M + "hv.c:700",
      "HV: Entering guest secondary 3 at 0x1000", kind="min", min_count=7, unless=CRASHED),
    R("runtime", "boot", OK, r"HV: guest runtime ready",
      "the guest enabled the USB controller interrupt", "", M + "hv.c:1054",
      "HV: guest runtime ready; boot tick 1000Hz -> 250Hz"),
    R("nvme-ans", "disk", FAIL, r"HV: NVMe backend: Apple ANS initialization failed",
      "the internal SSD (ANS) did not start: Windows cannot boot",
      "cold-boot the Air; j613 again; " + SEND, M + "hv_nvme.c:294",
      "HV: NVMe backend: Apple ANS initialization failed"),
    R("nvme-ns", "disk", FAIL, r"HV: NVMe backend: Identify Namespace 1 failed",
      "the internal SSD did not identify its namespace", "cold-boot the Air; j613 again",
      M + "hv_nvme.c:300", "HV: NVMe backend: Identify Namespace 1 failed"),
    R("nvme-boot", "disk", FAIL, r"nvme: ANS did not boot correctly",
      "the SSD controller (ANS) did not boot", "cold-boot the Air; j613 again",
      M + "nvme.c:365", "nvme: ANS did not boot correctly."),
    R("nvme-flush", "disk", WARN, r"HV: NVMe shutdown: backend flush failed",
      "the SSD flush at shutdown failed (Windows may check the disk next boot)", SEND,
      M + "hv_nvme.c:365", "HV: NVMe shutdown: backend flush failed"),
    R("psci-fatal", "boot", FAIL, r"PSCI setup fatal error",
      "m1n1 could not set up CPU power control (PSCI)", SEND,
      M + "hv_psci.c:384", "PSCI setup fatal error: Error getting /arm-io/pmgr node"),
    R("irq-collide", "boot", WARN, r"HV: dropping AIC IRQ \d+: collides",
      "a hardware interrupt collides with a synthetic one and was dropped", SEND,
      M + "hv_exc.c:2059",
      "HV: dropping AIC IRQ 67: collides with a synthetic vINTID (NVMe 64, AVHD 65, "
      "battery 66, Wi-Fi 67, lid 68)"),
    R("old-m1n1", "boot", WARN, r"WARNING: this m1n1 cannot ([^(\n]*)",
      "a switch is on but this build's m1n1 cannot do it: {1}",
      "j613 status; turn that switch off or use a newer build",
      "run_uefi.py:167", "WARNING: this m1n1 cannot set the CPU clocks (no P_HV_CPUFREQ)"),
    R("clock-unset", "boot", WARN, r"WARNING: guest clock not set",
      "the Windows clock was not set (Windows starts in 2019)", SEND,
      "run_uefi.py:766", "WARNING: guest clock not set (no room)"),

    # --- memory controller / SError hypotheses (docs/J613-GLASS-R3-mcc.md) ---------------
    R("mcc-t8122", "memory", OK, r"MCC: Initialized T8122 MCCs",
      "memory controller (T8122 MCC) initialised", "", M + "mcc.c:506",
      "MCC: Initialized T8122 MCCs (2 instances, 4 planes, 8 channels)"),
    R("mcc-tz-cover", "memory", OK, r"MCC: TZ windows cover iBoot's ADT TZ carveouts",
      "TrustZone windows match iBoot's carveout list", "", M + "mcc.c:315",
      "MCC: TZ windows cover iBoot's ADT TZ carveouts (2 of 2 listed)"),
    R("mcc-tz-mapped", "memory", FAIL, r"TZ carveouts stay mapped",
      "TrustZone carveouts stay mapped (the likely SError cause)", SEND,
      M + "mcc.c:250", "MMU: no TZ windows and no usable ADT TZ carveout list: TZ carveouts "
      "stay mapped"),
    R("mcc-tz-differ", "memory", WARN, r"do not cover the ADT list: unmapping",
      "the MCC TrustZone windows differ from iBoot's list (iBoot's list unmapped instead)",
      SEND, M + "mcc.c:252", "MMU: MCC TZ windows do not cover the ADT list: unmapping "
      "iBoot's TZ carveout list instead"),
    R("mcc-ro", "memory", WARN, r"RO region .*\(ENABLED",
      "an AMCC read-only region is enabled (SError hypothesis 4)", SEND,
      M + "mcc.c:626", "MCC: AMCC0 plane 0 RO region lower 0x1 upper 0x2 enable 0x1 lock 0x0 "
      "wdis 0x0 (ENABLED: CPU writes inside are refused)"),
    R("mcc-livelog", "memory", FAIL, r"MCC: live log .*OVERLAPS",
      "a coprocessor writes its live log inside m1n1 (memory corruption)", SEND,
      M + "mcc.c:657", "MCC: live log dcp 0x10000+0x4000: OVERLAPS m1n1 bss (m1n1 base + "
      "0x1000)"),
    R("mtp-iova", "memory", FAIL, r"iova window OUTSIDE",
      "the keyboard coprocessor DMA window lies outside its DART (DMA can fault)", SEND,
      M + "hv_mtp.c:122", "hv_mtp: ADT vm-size 0x1000: iova window OUTSIDE [vm-base, "
      "vm-base+vm-size)"),
    R("m3-tune", "memory", INFO, r"M3 tune: mask 0x([0-9a-f]+) requested",
      "M3 CPU tuning on (mask 0x{1})", "", M + "chickens.c:251",
      "M3 tune: mask 0x4 requested (opt-in, default 0)"),
    R("m3-notcpu", "memory", WARN, r"M3 tune: not a T8122 CPU",
      "M3 tuning asked for, but the CPU is not T8122: ignored", "j613 m3 off",
      M + "chickens.c:242", "M3 tune: not a T8122 CPU, mask 0x4 ignored"),

    # --- keyboard / trackpad (MTP) ------------------------------------------------------
    R("mtp-off", "keyboard", INFO, r"dchid: MTP bring-up disabled by the host",
      "keyboard/trackpad off for this run (j613 mtp off)", "", M + "hv_dchid.c:948",
      "dchid: MTP bring-up disabled by the host"),
    R("mtp-running", "keyboard", OK, r"hv_mtp: MTP running", "keyboard coprocessor running",
      "", M + "hv_mtp.c:156", "hv_mtp: MTP running"),
    R("mtp-rtkit-boot", "keyboard", FAIL, r"hv_mtp: RTKit boot failed",
      "the keyboard coprocessor (MTP) firmware did not boot", "cold-boot the Air; j613 again",
      M + "hv_mtp.c:151", "hv_mtp: RTKit boot failed"),
    R("mtp-asc", "keyboard", FAIL, r"hv_mtp: asc_init failed",
      "the keyboard coprocessor could not be reached", SEND, M + "hv_mtp.c:82",
      "hv_mtp: asc_init failed"),
    R("mtp-rtkit-err", "keyboard", FAIL, r"hv_mtp: RTKit error (-?\d+), MTP stopped",
      "the keyboard coprocessor stopped mid-run (RTKit error {1})", SEND,
      M + "hv_mtp.c:194", "hv_mtp: RTKit error -3, MTP stopped"),
    R("mtp-not-running", "keyboard", FAIL, r"dchid: MTP not running",
      "no keyboard/trackpad: the coprocessor (MTP) is not running", SEND,
      M + "hv_dchid.c:1002", "dchid: MTP not running, no built-in keyboard/trackpad"),
    R("avhd-map", "keyboard", FAIL, r"dchid: cannot map the AVHD device",
      "the keyboard device page (AVHD) could not be mapped for Windows", SEND,
      M + "hv_dchid.c:996", "dchid: cannot map the AVHD device at 0x5300000000"),
    R("bringup-done", "keyboard", OK, r"dchid: bring-up done after",
      "keyboard up in m1n1", "", M + "hv_dchid.c:1036",
      "dchid: bring-up done after 812 ms (keyboard ready, trackpad ready)"),
    R("bringup-incomplete", "keyboard", FAIL,
      r"dchid: bring-up incomplete after \d+ ms \(keyboard ([^,]*), trackpad ([^)]*)\)",
      "keyboard bring-up incomplete (keyboard {1}, trackpad {2})",
      "j613 again (if it repeats: j613 mtp off)", M + "hv_dchid.c:1036",
      "dchid: bring-up incomplete after 5000 ms (keyboard not ready, trackpad absent)"),
    R("tx-stuck", "keyboard", WARN, r"dchid: TX FIFO stuck",
      "commands to the keyboard coprocessor got stuck", SEND, M + "hv_dchid.c:708",
      "dchid: TX FIFO stuck (iface 1 report 0x40)"),
    R("cmd-timeout", "keyboard", WARN, r"dchid: command 0x[0-9a-f]+ to \S+ timed out",
      "a keyboard/trackpad command timed out", SEND, M + "hv_dchid.c:716",
      "dchid: command 0x40 to multi-touch timed out"),
    R("bad-checksum", "keyboard", WARN, r"dchid: bad checksum",
      "damaged keyboard/trackpad packets (bad checksum)", SEND, M + "hv_dchid.c:598",
      "dchid: bad checksum (iface 2 ch 0x11 len 64)"),
    R("layout-unknown", "keyboard", WARN, r"dchid: keyboard layout unknown",
      "keyboard layout unknown: ISO keys not swapped", "", M + "hv_dchid.c:967",
      "dchid: keyboard layout unknown (no kblang-calibration), no ISO swap"),
    R("led-failed", "keyboard", WARN, r"dchid: keyboard LED report failed",
      "Caps Lock LED disabled (LED report failed)", "", M + "hv_dchid.c:923",
      "dchid: keyboard LED report failed, Caps Lock LED disabled"),
    R("tp-staged", "trackpad", INFO, r"dchid: trackpad firmware staged",
      "trackpad firmware on for this run", "", M + "hv_dchid.c:955",
      "dchid: trackpad firmware staged (412345 bytes)"),
    R("tp-up", "trackpad", OK, r"dchid: trackpad \d+ x \d+ \(1/100 mm\)", "trackpad up", "",
      M + "hv_dchid.c:863", "dchid: trackpad 12194 x 7408 (1/100 mm), x -6097..6097 y "
      "-3704..3704"),
    R("tp-hidf", "trackpad", FAIL, r"dchid: trackpad firmware is not a valid HIDF container",
      "the trackpad firmware file is not valid",
      "reinstall it (tools/j613/extract-tpmtfw.py, then j613 fw), or " + TP_OFF,
      M + "hv_dchid.c:811", "dchid: trackpad firmware is not a valid HIDF container"),
    R("tp-dma", "trackpad", FAIL, r"dchid: cannot DMA-map the trackpad firmware",
      "the trackpad firmware could not be DMA-mapped", TP_OFF, M + "hv_dchid.c:824",
      "dchid: cannot DMA-map the trackpad firmware"),
    R("tp-start", "trackpad", FAIL, r"dchid: trackpad start failed",
      "the trackpad did not start after its firmware", TP_OFF, M + "hv_dchid.c:839",
      "dchid: trackpad start failed"),
    R("tp-notready", "trackpad", FAIL, r"dchid: trackpad not ready after firmware",
      "the trackpad was not ready after its firmware", TP_OFF, M + "hv_dchid.c:853",
      "dchid: trackpad not ready after firmware"),
    R("tp-never", "trackpad", FAIL, r"dchid: trackpad \d+ x \d+ \(1/100 mm\)",
      "trackpad firmware was sent but the trackpad never came up", TP_OFF,
      M + "hv_dchid.c:863", "dchid: trackpad 12194 x 7408 (1/100 mm), x 0..1 y 0..1",
      kind="expect", when=r"dchid: trackpad firmware staged", when_src=M + "hv_dchid.c:955",
      when_ex="dchid: trackpad firmware staged (412345 bytes)",
      unless=r"dchid: trackpad (start failed|not ready after|firmware is not a valid)|"
             r"cannot DMA-map the trackpad|" + CRASHED),
    R("tp-dims", "trackpad", WARN, r"dchid: trackpad dimensions unavailable",
      "trackpad size unknown to Windows", SEND, M + "hv_dchid.c:867",
      "dchid: trackpad dimensions unavailable (-2)"),
    R("tp-pm1", "trackpad", INFO, r"dchid: power method 2 rejected, falling back",
      "trackpad power method 2 rejected, method 1 used (expected on this Air)", "",
      M + "hv_dchid.c:791", "dchid: power method 2 rejected, falling back to method 1"),
    R("tp-unusable", "trackpad", WARN, r"dchid: trackpad report len \d+ \(\d+ fingers\) unusable",
      "unusable trackpad reports were dropped", SEND, M + "hv_dchid.c:518",
      "dchid: trackpad report len 3 (0 fingers) unusable, dropped"),
    # Windows side of the keyboard (AppleMtpInput reading the AVHD page)
    R("drv-magic", "keyboard", OK, r"dchid: avhd guest read MAGIC",
      "Windows keyboard driver started", "", M + "hv_dchid.c:345",
      "dchid: avhd guest read MAGIC (AppleMtpInput PrepareHardware ran)"),
    R("drv-none", "keyboard", WARN, r"dchid: avhd guest read MAGIC",
      "Windows booted but the keyboard driver never touched the device",
      "j613 input; then scripts/j613-windows-diag.sh in macOS on the Air "
      "(docs/J613-TONIGHT.md)", M + "hv_dchid.c:345",
      "dchid: avhd guest read MAGIC (AppleMtpInput PrepareHardware ran)", kind="expect",
      when=r"HV: Entering guest secondary", when_src=M + "hv.c:700",
      when_ex="HV: Entering guest secondary 1 at 0x1000",
      unless=r"dchid: MTP (bring-up disabled|not running)|" + CRASHED),
    R("drv-status", "keyboard", OK, r"dchid: avhd guest read STATUS",
      "keyboard driver polls the device", "", M + "hv_dchid.c:361",
      "dchid: avhd guest read STATUS (driver readiness poll)"),
    R("drv-nostatus", "keyboard", FAIL, r"dchid: avhd guest read STATUS",
      "the keyboard driver started but never polled STATUS (its start failed)", SEND,
      M + "hv_dchid.c:361", "dchid: avhd guest read STATUS (driver readiness poll)",
      kind="expect", when=r"dchid: avhd guest read MAGIC", when_src=M + "hv_dchid.c:345",
      when_ex="dchid: avhd guest read MAGIC (AppleMtpInput PrepareHardware ran)"),
    R("drv-pop", "keyboard", OK, r"dchid: avhd guest popped its first report",
      "keyboard input reaches Windows", "", M + "hv_dchid.c:326",
      "dchid: avhd guest popped its first report (driver drains input)"),
    R("drv-nopop", "keyboard", INFO, r"dchid: avhd guest popped its first report",
      "no key report reached Windows yet (no key pressed, or the driver stalls)", "",
      M + "hv_dchid.c:326", "dchid: avhd guest popped its first report (driver drains input)",
      kind="expect", when=r"dchid: avhd guest read STATUS", when_src=M + "hv_dchid.c:361",
      when_ex="dchid: avhd guest read STATUS (driver readiness poll)"),

    # --- battery (j613 battery on) --------------------------------------------------
    R("batt-on", "battery", INFO, r"battery: Windows battery ON",
      "battery switch on", "", M + "hv_battery.c:140",
      "battery: Windows battery ON (SMC read-only, 60 s refresh)"),
    R("batt-read", "battery", OK, r"battery: #\d+ \d+% ", "m1n1 reads the battery", "",
      M + "hv_battery.c:91", "battery: #1 87% AC charging fcc 4500 mAh design 4700 mAh 900 mA "
      "12800 mV cycles 12 cells 3 (keys 11111111)"),
    R("batt-smc", "battery", WARN, r"battery: SMC unavailable",
      "battery: the SMC was not readable", SEND, M + "hv_battery.c:56",
      "battery: SMC unavailable, keeping the last values"),
    R("batt-win", "battery", FAIL, r"battery: Windows read .* the first time",
      "battery on, but Windows never looked at it (Mu too old, or Windows did not boot)",
      "j613 battery off; " + SEND, M + "hv_battery.c:185",
      "battery: Windows read the battery flags (_STA) the first time (87%)", kind="expect",
      when=r"battery: Windows battery ON", when_src=M + "hv_battery.c:140",
      when_ex="battery: Windows battery ON (SMC read-only, 60 s refresh)",
      unless=CRASHED),

    # --- lid switch + power button (j613 lid on|poll) -------------------------------
    R("lid-on", "lid", INFO, r"lid: lid switch \+ power button ON",
      "lid switch + power button on", "", M + "hv_lid.c:290",
      "lid: lid switch + power button ON (SMC polled every 2 s, no events), setup 120 us"),
    R("lid-nosmc", "lid", FAIL, r"lid: SMC unavailable",
      "lid: the SMC was not readable, lid/button off", "j613 lid off; " + SEND,
      M + "hv_lid.c:253", "lid: SMC unavailable: lid switch + power button stay off"),
    R("lid-nokeys", "lid", FAIL, r"lid: SMC has neither MSLD nor bHLD",
      "lid: the SMC has no lid/button keys", "j613 lid off; " + SEND, M + "hv_lid.c:275",
      "lid: SMC has neither MSLD nor bHLD: lid switch + power button stay off"),
    R("lid-ntap", "lid", WARN, r"lid: NTAP write failed",
      "lid: SMC events unavailable, polling instead", "j613 lid poll",
      M + "hv_lid.c:260", "lid: NTAP write failed (-5): no SMC events, MSLD/bHLD read every "
      "1000 ms"),
    R("lid-mailbox", "lid", FAIL, r"lid: SMC mailbox error",
      "lid: SMC mailbox error (SMC firmware crashed?)", "j613 lid poll; " + SEND,
      M + "hv_lid.c:192", "lid: SMC mailbox error (RTKit crashed?): no more events; reads go on"),
    R("lid-readfail", "lid", FAIL, r"lid: \d+ SMC reads failed in a row",
      "lid: m1n1 stopped reading the lid (SMC reads failed)", SEND, M + "hv_lid.c:169",
      "lid: 5 SMC reads failed in a row: reads stopped, state kept"),
    R("lid-slow", "lid", WARN, r"lid: one SMC poll took",
      "lid: an SMC read was too slow, polling stopped", SEND, M + "hv_lid.c:163",
      "lid: one SMC poll took 60000 us (> 50000): polling stopped, state kept"),
    R("lid-win", "lid", FAIL, r"lid: Windows read the lid/button flags",
      "lid on, but Windows never looked at the lid/button (Mu without LID0/PWRB?)",
      "j613 lid off; " + SEND, M + "hv_lid.c:347",
      "lid: Windows read the lid/button flags the first time (_STA/_LID: lid open, power "
      "button present)", kind="expect", when=r"lid: lid switch \+ power button ON",
      when_src=M + "hv_lid.c:290",
      when_ex="lid: lid switch + power button ON (x), setup 1 us",
      unless=CRASHED),
    R("lid-ged", "lid", WARN, r"lid: Windows connected the lid/button event interrupt",
      "lid on, but Windows never connected the lid/button interrupt (GED)", SEND,
      M + "hv_lid.c:100", "lid: Windows connected the lid/button event interrupt (GED, "
      "vINTID 68)", kind="expect", when=r"lid: Windows read the lid/button flags",
      when_src=M + "hv_lid.c:347",
      when_ex="lid: Windows read the lid/button flags the first time (_STA/_LID: lid open, "
      "power button present)"),

    # --- keyboard backlight (j613 kbdlight on) --------------------------------------
    R("kbl-on", "kbdlight", OK, r"kbdlight: on, level", "keyboard backlight on", "",
      M + "hv_kbdlight.c:78", "kbdlight: on, level 3/8 (Fn+F5 darker, Fn+F6 brighter)"),
    R("kbl-power", "kbdlight", FAIL, r"kbdlight: cannot power up",
      "keyboard backlight could not be powered", "j613 kbdlight off", M + "hv_kbdlight.c:70",
      "kbdlight: cannot power up /arm-io/fpwm1, off"),
    R("kbl-adt", "kbdlight", WARN, r"kbdlight: (no \S+ in the ADT|\S+ at 0x[0-9a-f]+, Linux)",
      "keyboard backlight off: the ADT does not match", "j613 kbdlight off",
      M + "hv_kbdlight.c:61", "kbdlight: no /arm-io/fpwm1 in the ADT, off"),

    # --- SMC sensors (j613 sensors on) ----------------------------------------------
    R("sens-on", "sensors", INFO, r"sensors: ON \(", "SMC sensors on", "",
      M + "hv_sensors.c:140", "sensors: ON (SMC read-only, 10 s refresh, AVHD +0x200)"),
    R("sens-none", "sensors", FAIL, r"sensors: 0 of \d+ keys present",
      "no SMC sensor key found (the key-info reply format is wrong?)", "j613 sensors off; " + SEND,
      M + "hv_sensors.c:54", "sensors: 0 of 14 keys present (mask 0x0000, caps 0x0)"),
    R("sens-keys", "sensors", OK, r"sensors: [1-9]\d* of \d+ keys present",
      "SMC sensor keys found", "", M + "hv_sensors.c:54",
      "sensors: 12 of 14 keys present (mask 0x3fff, caps 0x3)"),
    R("sens-smc", "sensors", WARN, r"sensors: SMC unavailable",
      "sensors: the SMC was not readable", SEND, M + "hv_sensors.c:91",
      "sensors: SMC unavailable, keeping the last values"),
    R("sens-slow", "sensors", WARN, r"sensors: refresh took",
      "sensors: SMC reads were slow (refresh slowed down)", SEND, M + "hv_sensors.c:117",
      "sensors: refresh took 80 ms, period now 20 s"),
    R("sens-reading", "sensors", WARN, r"sensors: #\d+ cpu max",
      "sensors on, but no reading was logged", SEND, M + "hv_sensors.c:65",
      "sensors: #1 cpu max 45.5 C", kind="expect", when=r"sensors: ON \(",
      when_src=M + "hv_sensors.c:140",
      when_ex="sensors: ON (SMC read-only, 10 s refresh, AVHD +0x200)",
      unless=r"sensors: 0 of \d+ keys present|sensors: SMC unavailable"),

    # --- CPU clocks (j613 cpu fixed|auto) -------------------------------------------
    R("cpu-timeout", "cpu", FAIL, r"cpufreq: Timed out waiting for cluster",
      "a CPU cluster did not switch its clock", "j613 cpu off", M + "cpufreq.c:100",
      "cpufreq: Timed out waiting for cluster ECPU P-State switch"),
    R("cpu-busy", "cpu", FAIL, r"cpufreq: .*FAILED \(BUSY stuck\)",
      "a CPU clock change got stuck: the governor stopped", "j613 cpu off; " + SEND,
      M + "hv_cpufreq.c:207",
      "cpufreq: P cluster P-state 3 -> 6 FAILED (BUSY stuck): the governor stops "
      "touching it, its state is unknown"),
    R("cpu-failsafe", "cpu", WARN, r"cpufreq: .*FAIL SAFE",
      "CPU clocks capped (fail safe: temperature reads failed)", SEND,
      M + "hv_cpufreq.c:272",
      "cpufreq: FAIL SAFE at 12 s: die sensors read 0x0 of 0x3f: caps E 1020 MHz P "
      "1500 MHz until 3 clean reads"),
    R("cpu-hot", "cpu", WARN, r"cpufreq: .*hottest \S+ 1[0-9]{2}\.\d C",
      "a CPU die reached 100 C or more", "j613 cpu off; " + SEND, M + "hv_cpufreq.c:224",
      "cpufreq: thermal control at 300 s: hottest Tp01 101.5 C, cap, caps E 1020 MHz P 1500 MHz"),
    R("cpu-armed", "cpu", OK, r"cpufreq: auto: governor armed", "CPU clock governor running",
      "", M + "hv_cpufreq.c:383", "cpufreq: auto: governor armed (load every 100 ms, 6/6 die "
      "sensors every 1000 ms, "),
    R("cpu-sensor", "cpu", WARN, r"cpufreq: sensor \S+ not usable",
      "a CPU temperature sensor is not usable", SEND, M + "hv_cpufreq.c:380",
      "cpufreq: sensor Tp01 not usable (raw 0x00000000)"),
    R("cpu-refused", "cpu", FAIL, r"cpufreq: mode \d+ refused|WARNING: m1n1 refused the CPU clock",
      "m1n1 refused the CPU clock mode", "j613 cpu off", M + "hv_cpufreq.c:338",
      "cpufreq: mode 2 refused (not a T8122)"),
    R("cpu-auto-smc", "cpu", WARN, r"cpufreq: auto: SMC unavailable",
      "CPU governor without temperatures (SMC unavailable)", "j613 cpu off",
      M + "hv_cpufreq.c:370", "cpufreq: auto: SMC unavailable"),

    # --- PMP (j613 pmp probe|start|on) ----------------------------------------------
    R("pmp-mode", "pmp", INFO, r"pmp: mode \d+ \(([^)\n]*)\)", "PMP switch: {1}", "",
      M + "hv_pmp.c:114", "pmp: mode 1 (probe)"),
    R("pmp-refused", "pmp", FAIL, r"pmp: REFUSED",
      "PMP checks refused the start (nothing written)", "j613 pmp off; " + SEND,
      M + "hv_pmp.c:136", "pmp: REFUSED: image uuid; nothing written, the PMP stays halted"),
    R("pmp-passed", "pmp", OK, r"pmp: checks passed", "PMP checks passed", "",
      M + "hv_pmp.c:741", "pmp: checks passed"),
    R("pmp-nocheck", "pmp", WARN, r"pmp: checks passed",
      "PMP probe asked for, but the checks never finished", SEND, M + "hv_pmp.c:741",
      "pmp: checks passed", kind="expect", when=r"pmp: mode [1-3] \(",
      when_src=M + "hv_pmp.c:114", when_ex="pmp: mode 1 (probe)",
      unless=r"pmp: REFUSED|pmp: not T8122"),
    R("pmp-failed", "pmp", FAIL, r"pmp: FAILED",
      "the PMP start failed: power states may be frozen",
      "j613 pmp off; cold-boot the Air", M + "hv_pmp.c:754",
      "pmp: FAILED after the start: RTKit boot / endpoint 0x20; reboot to recover"),
    R("pmp-ready", "pmp", OK, r"pmp: READY", "PMP started", "", M + "hv_pmp.c:777",
      "pmp: READY: status 0x1 request 0x1 ack 0x1, 12 firmware messages"),
    R("pmp-floor", "pmp", OK, r"pmp: floor ON", "PMP memory floor on", "", M + "hv_pmp.c:721",
      "pmp: floor ON: PACC0 0x2004000200000000, DVFS-STATE 0x11"),
    R("pmp-floor-no", "pmp", WARN, r"pmp: floor (not confirmed|REFUSED)",
      "the PMP memory floor did not take (released)", SEND, M + "hv_pmp.c:725",
      "pmp: floor not confirmed (DVFS-STATE 0x0): released to level 0"),

    # --- display / screen -------------------------------------------------------
    R("dcp-oslog-ok", "display", OK, r"display: DCP __OS_LOG is outside m1n1",
      "display coprocessor log is outside m1n1 and Windows RAM", "", M + "hv_display.c:161",
      "display: DCP __OS_LOG is outside m1n1 and the guest's RAM: OK"),
    R("dcp-oslog-in", "display", WARN, r"display: WARNING: the running DCP writes its __OS_LOG",
      "the display coprocessor writes its log inside m1n1 or Windows RAM", SEND,
      M + "hv_display.c:150",
      "display: WARNING: the running DCP writes its __OS_LOG (0x1000+0x100) inside "
      "the RAM Windows may allocate; it needs a reserved entry in the guest memory "
      "map"),
    R("dcp-seg-ram", "display", WARN, r"display: WARNING: a DCP firmware segment lies in guest RAM",
      "a display firmware segment lies in Windows RAM", SEND, M + "hv_display.c:164",
      "display: WARNING: a DCP firmware segment lies in guest RAM"),
    R("dcp-probe-fault", "display", FAIL, r"display: probe: .*faulted",
      "the display probe faulted and stopped", "j613 display probe off; " + SEND,
      M + "hv_display.c:366", "display: probe: DCP CPU registers faulted, stopping"),
    R("dcp-notmapped", "display", WARN, r"display: probe: seg \d+ DVA 0x[0-9a-f]+ NOT mapped",
      "a display firmware segment is not mapped in its DART", SEND, M + "hv_display.c:407",
      "display: probe: seg 2 DVA 0x1000 NOT mapped in dart-dcp (-2): m1n1's "
      "display_start_dcp() would map it and reset the running DCP"),
    R("mirror-rejected", "display", WARN, r"WARNING: m1n1 rejected the Air screen mirror",
      "the Air screen mirror was rejected (browser viewer still works)", "j613 screen off",
      "run_uefi.py:436", "WARNING: m1n1 rejected the Air screen mirror (see hv.log 'fb mirror')"),
    R("mirror-nofb", "display", WARN, r"HV: fb mirror: no boot framebuffer mapped",
      "no boot framebuffer for the Air screen mirror", "j613 screen off", M + "hv.c:163",
      "HV: fb mirror: no boot framebuffer mapped"),

    # --- USB ----------------------------------------------------------------------
    R("usb-handoff", "usb", WARN, r"HV: xHCI handoff reset timed out",
      "USB controller handoff timed out (USB in Windows may not work)", SEND,
      M + "hv_vgic.c:497", "HV: xHCI handoff reset timed out USBCMD=0x0 USBSTS=0x1"),
    R("usb-dart", "usb", FAIL, r"HV: xHCI DART init failed",
      "USB controller DMA (DART) setup failed", SEND, M + "hv_vgic.c:151",
      "HV: xHCI DART init failed dart0=0x0 dart1=0x0"),
    R("usb-reset-skip", "usb", WARN, r"usb: ordered reset skipped",
      "the ordered USB reset was skipped (PIPE mux not dummy)", "j613 usb normal",
      M + "usb.c:788", "usb: ordered reset skipped, PIPE mux 0x3 is not dummy"),
    R("usb-dwc3", "usb", FAIL, r"usb: ordered reset: DWC3 ID 0x[0-9a-f]+ unexpected",
      "the ordered USB reset stopped (unexpected controller ID)", "j613 usb normal; " + SEND,
      M + "usb.c:821", "usb: ordered reset: DWC3 ID 0x0 unexpected, stopping"),
    R("usb-reset-done", "usb", OK, r"usb: ordered reset done", "ordered USB reset ran", "",
      M + "usb.c:825", "usb: ordered reset done: GCTL=0x1 GUSB2PHYCFG=0x2 SIG=0x3 aon=0x4"),
    R("usb-tunables-none", "usb", INFO, r"usb: DRD tunables: no ",
      "the ADT has no USB DRD tunables: the run equals j613 usb reset", "",
      M + "usb.c:732", "usb: DRD tunables: no /arm-io/usb-drd1"),
    R("usbhp-fail", "usb", FAIL, r"usbhp: RESULT FAIL",
      "USB hot-plug failed (see j613 input, USB hot-plug section)", "j613 usb normal; " + SEND,
      M + "hv_usb_hotplug.c:345",
      "usbhp: RESULT FAIL: Windows did not reset the controller within 2000 ms "
      "(USBSTS read 3 times, IMAN 0 times); HCE/HSE taken back, USB stays as before"),
    R("usbhp-ok", "usb", OK, r"usbhp: RESULT \S+ OK", "USB hot-plug worked", "",
      M + "hv_usb_hotplug.c:291",
      "usbhp: RESULT attach OK: port connected 120 ms after Windows' controller reset"
      " P1=0x1 P2=0x0 irqs=4"),
    R("usbhp-hpm1", "usb", WARN, r"usbhp: hpm1 unreadable for",
      "USB hot-plug watch stopped: the port controller was unreadable", SEND,
      M + "hv_usb_hotplug.c:228",
      "usbhp: hpm1 unreadable for 5 reads: watch stopped for this run, Windows "
      "untouched from here on"),
    R("bt-ok", "bt", OK, r"bt: probe OK", "Bluetooth function found", "",
      M + "hv_usbio.c:204", "bt: probe OK: BCM4388 Bluetooth function present, MSI capable"),
    R("bt-nowifi", "bt", WARN, r"bt: needs `j613 wifi probe`",
      "the Bluetooth probe needs the Wi-Fi probe in the same run", "j613 wifi probe",
      M + "hv_usbio.c:131",
      "bt: needs `j613 wifi probe` (or boot) in the same run: the Bluetooth function "
      "sits behind the Wi-Fi function's PCIe link"),
    R("bt-nomsi", "bt", WARN, r"bt: no MSI capability",
      "the Bluetooth function has no MSI (a driver would storm on INTx)", SEND,
      M + "hv_usbio.c:183", "bt: no MSI capability (hci_bcm4377 and Glass need MSI: INTx "
      "storms)"),

    # --- Wi-Fi (no log text shown: lines carry network names) -----------------------
    R("wifi-nolink", "wifi", FAIL, r"wlan: link (up after|already up)",
      "no PCIe link to the Wi-Fi chip", "j613 wifi off; " + SEND, M + "wlan.c:213",
      "wlan: link up after 12 ms", kind="expect", when=r"wlan: probe \(",
      when_src=M + "wlan.c:288", when_ex="wlan: probe (PCIe link, chip id, cores, OTP)",
      show=False),
    R("wifi-probe", "wifi", OK, r"wlan: probe OK", "Wi-Fi chip found", "", M + "wlan.c:309",
      "wlan: probe OK", show=False),
    R("wifi-nofw", "wifi", WARN, r"WARNING: no Wi-Fi firmware for this chip",
      "no Wi-Fi firmware for this chip", "j613 wififw", "run_uefi.py:663",
      "WARNING: no Wi-Fi firmware for this chip in firmware/wifi (`j613 wififw`)", show=False),
    R("wifi-fwstart", "wifi", FAIL, r"wlan: firmware did not start",
      "the Wi-Fi firmware did not start", "j613 wifisel; " + SEND, M + "brcm.c:785",
      "wlan: firmware did not start (no shared RAM address after 5 s)", show=False),
    R("wifi-fwup", "wifi", OK, r"wlan: firmware started after", "Wi-Fi firmware running", "",
      M + "brcm.c:793", "wlan: firmware started after 900 ms", show=False),
    R("wifi-rings", "wifi", FAIL, r"wlan: ring setup FAILED",
      "Wi-Fi message rings could not be set up", SEND, M + "wlan.c:359",
      "wlan: ring setup FAILED", show=False),
    R("wifi-dart", "wifi", FAIL, r"wlan: DART fault",
      "the Wi-Fi chip hit a DMA (DART) fault", "j613 wifi off; " + SEND, M + "brcm_msgbuf.c:135",
      "wlan: DART fault after init: error 0x00000001 at 0x000001000", show=False),
    R("wifi-ioctl", "wifi", FAIL, r"wlan: no answer to the first ioctl",
      "the Wi-Fi control channel does not answer", SEND, M + "brcm_fwil.c:300",
      "wlan: no answer to the first ioctl (cur_etheraddr): the control path is not "
      "working",
      show=False),
    R("wifi-ifup-fail", "wifi", FAIL, r"wlan: interface up: failed",
      "Wi-Fi dongle init failed", SEND, M + "brcm_fwil.c:367", "wlan: interface up: failed",
      show=False),
    R("wifi-connected", "wifi", OK, r"wlan: CONNECTED to", "Wi-Fi connected", "",
      M + "brcm_fwil.c:681",
      "wlan: CONNECTED to 00:11:22:33:44:55, RSSI -50 dBm, 3 frames received so far; "
      '"x" WPA2, channel 36', show=False),
    R("wifi-sae", "wifi", FAIL, r"SAE authentication failed",
      "Wi-Fi WPA3 authentication failed (wrong password?)",
      'j613 wifi add "<name>" (type the password again)', M + "brcm_fwil.c:654",
      "SAE authentication failed (wrong password?)", unless=r"wlan: CONNECTED to", show=False),
    R("wifi-handshake", "wifi", FAIL, r"handshake timeout \(wrong",
      "Wi-Fi WPA2 handshake failed (wrong password?)",
      'j613 wifi add "<name>" (type the password again)', M + "brcm_fwil.c:657",
      "handshake timeout (wrong password?)", unless=r"wlan: CONNECTED to", show=False),
    R("wifi-notseen", "wifi", WARN, r"not seen \(out of range",
      "a saved Wi-Fi network was not in range (or hidden, or 6 GHz only)", "",
      M + "brcm_conn.c:274",
      'wlan: scan: "x" not seen (out of range, hidden, or 6 GHz only); trying a '
      "direct join",
      show=False),
    R("wifi-nojoin", "wifi", WARN, r"wlan: no saved network joined",
      "no saved Wi-Fi network joined (m1n1 keeps scanning)", "j613 wifi list",
      M + "brcm_conn.c:309",
      "wlan: no saved network joined (round 1); next scan in 5 s",
      unless=r"wlan: CONNECTED to", show=False),
    R("wifi-lost", "wifi", WARN, r"wlan: link lost", "Wi-Fi link was lost during the run", "",
      M + "brcm_conn.c:490",
      "wlan: link lost (reason 4); reconnecting unless the firmware gets it back "
      "within 5 s", show=False),
    R("vnet-up", "wifi", OK, r"vnet: guest driver up", "Windows Wi-Fi adapter driver running",
      "", M + "hv_vnet.c:533", "vnet: guest driver up (features 0x1, rx queue 256, tx queue "
      "256 entries)", show=False),
    R("vnet-nodrv", "wifi", WARN, r"vnet: guest driver up",
      "no Windows driver on the Wi-Fi adapter (NetKVM)",
      "scripts/j613-netkvm.sh in macOS on the Air, then boot Windows once", M + "hv_vnet.c:533",
      "vnet: guest driver up (features 0x1, rx queue 256, tx queue 256 entries)",
      kind="expect", when=r"vnet: BAR0 at", when_src=M + "hv_vnet.c:733",
      when_ex="vnet: BAR0 at 0x1000 (virtio-net 00:01.0, INTA -> vINTID 67)", show=False),
    R("vnet-error", "wifi", FAIL, r"vnet: device error",
      "the Windows Wi-Fi adapter hit a device error", SEND, M + "hv_vnet.c:281",
      "vnet: device error (bad descriptor): NEEDS_RESET", show=False),

    # --- switches the run used (run_uefi.py prints) -----------------------------------
    R("sw-mtp-off", "switch", INFO, r"J613 MTP bring-up disabled", "mtp off", "",
      "run_uefi.py:452", "J613 MTP bring-up disabled (firmware/no-mtp)"),
    R("sw-tp", "switch", INFO, r"J613 trackpad firmware staged", "trackpad fw on", "",
      "run_uefi.py:471", "J613 trackpad firmware staged: firmware/tpmtfw-j613.bin (1 bytes)"),
    R("sw-screen", "switch", INFO, r"Air screen mirror enabled", "screen on", "",
      "run_uefi.py:433", "Air screen mirror enabled"),
    R("sw-cpu", "switch", INFO, r"CPU clocks: (\w+)", "cpu {1}", "", "run_uefi.py:163",
      "CPU clocks: auto (governor) (hv.log 'cpufreq:')"),
    R("sw-m3", "switch", INFO, r"M3 tuning: ([\w-]+)", "m3 {1}", "", "run_uefi.py:313",
      "M3 tuning: dc-mva ON (hv.log 'M3 tune:')"),
    R("sw-usbio", "switch", INFO, r"usbio: (\w+).*\(hv\.log 'usb: diag:'", "usbio {1}", "",
      "run_uefi.py:490", "usbio: diag (hv.log 'usb: diag:' / 'bt:')"),
    R("sw-usbreset", "switch", INFO, r"Guest USB: ordered PHY \+ DWC3 reset", "usb reset", "",
      "run_uefi.py:506", "Guest USB: ordered PHY + DWC3 reset at the OS controller reset ON"),
    R("sw-usbhp", "switch", INFO, r"Guest USB hot-plug: (\w+)", "usb hotplug {1}", "",
      "run_uefi.py:524", "Guest USB hot-plug: on (hv.log 'usbhp:')"),
    R("sw-battery", "switch", INFO, r"Windows battery: SMC battery keys", "battery on", "",
      "run_uefi.py:536", "Windows battery: SMC battery keys -> ACPI BAT0/ADP1 ON"),
    R("sw-lid", "switch", INFO, r"Windows lid switch \+ power button: (\w+)", "lid {1}", "",
      "run_uefi.py:552", "Windows lid switch + power button: on (hv.log 'lid:')"),
    R("sw-sensors", "switch", INFO, r"SMC sensors \(read-only", "sensors on", "",
      "run_uefi.py:561", "SMC sensors (read-only, hv.log 'sensors:'): ON"),
    R("sw-pmp", "switch", INFO, r"PMP: (\w+).*\(hv\.log 'pmp:'\)", "pmp {1}", "",
      "run_uefi.py:584", "PMP: probe (hv.log 'pmp:')"),
    R("sw-kbdlight", "switch", INFO, r"Keyboard backlight ON", "kbdlight on", "",
      "run_uefi.py:613", "Keyboard backlight ON, level 3/8 (Fn+F5 darker, Fn+F6 brighter)"),
    R("sw-wifi-probe", "switch", INFO, r"Wi-Fi probe: ", "wifi probe", "", "run_uefi.py:656",
      "Wi-Fi probe: OK: chip 4388 rev 4, ", show=False),
    R("sw-wifi-boot", "switch", INFO, r"Wi-Fi firmware boot \+ dongle init", "wifi boot", "",
      "run_uefi.py:691", "Wi-Fi firmware boot + dongle init: OK ", show=False),
    R("sw-clock", "switch", INFO, r"Guest clock: .*j613 clock on", "clock not real time", "",
      "run_uefi.py:764", "Guest clock: 2024-04-02 (`j613 clock on` for the real time)"),

    # --- other parts of the report --------------------------------------------------
    # input.txt (j613 input) is only read when the report has no hv.log (it is made from it)
    R("input-fail", "keyboard", FAIL, r"\[FAIL\] (.*)", "j613 input: {1}", SEND,
      "scripts/j613-input.sh:14", "  [FAIL] MTP coprocessor not running", part="input",
      each=True),
    # doctor.txt (j613 doctor at collect time): setup problems for the next run
    # (not: the Air's USB link, which is down whenever the report is made after a run)
    R("doctor-fail", "setup", WARN,
      r"\[FAIL\] ((?!Air not at|only one /dev/cu)[^\n]*)\n\s*fix: ([^\n]*)", "setup: {1}", "{2}",
      "scripts/j613-doctor.sh:11", "  [FAIL] repo 2 commit(s) behind origin (j613-bringup)\n"
      "         fix: j613 pull", part="doctor", each=True),
]

# Parts of a report: name -> the file names that make it up (first group found wins).
PARTS = {
    "hv": [["hv.log"], ["hv-head.log", "hv-tail.log"], ["run/hv-head.log", "run/hv-tail.log"]],
    "summary": [["run/summary.txt"], ["summary.txt"]],
    "console": [["run/console.log"], ["console.log"]],
    "input": [["input.txt"]],
    "doctor": [["doctor.txt"]],
    "status": [["status.txt"]],
    "repo": [["repo.txt"]],
    "folder": [["run/FOLDER"]],
}
SINGLE = {"input.txt": "input", "doctor.txt": "doctor", "status.txt": "status",
          "summary.txt": "summary", "console.log": "console", "repo.txt": "repo"}
MAX_MEMBER = 160 << 20

# experimental switches: (hv.log line, the command that turns it off)
EXPERIMENTAL = [(r"Windows battery: SMC battery keys", "j613 battery off"),
                (r"Windows lid switch \+ power button: ", "j613 lid off"),
                (r"SMC sensors \(read-only.*ON", "j613 sensors off"),
                (r"PMP: (probe|start|on)", "j613 pmp off"),
                (r"CPU clocks: (fixed|auto)", "j613 cpu off"),
                (r"M3 tuning: .* ON", "j613 m3 off"),
                (r"usbio: (diag|gblhost|bt)", "j613 usbio off"),
                (r"Guest USB hot-plug: (on|watch)", "j613 usb normal"),
                (r"Guest USB: ordered PHY", "j613 usb normal"),
                (r"Keyboard backlight ON", "j613 kbdlight off"),
                (r"Wi-Fi (probe|firmware boot)", "j613 wifi off"),
                (r"Air screen mirror enabled", "j613 screen off")]


# ---------------------------------------------------------------------------------------
# Never print secrets
# ---------------------------------------------------------------------------------------
_PW = re.compile(r"(?i)(pass(?:word|phrase)?|psk|pmk)\b.*")
_QUOTED = re.compile(r"\"[^\"\n]*\"?|'[^'\n]*'?")
_NET = re.compile(r"(?i)wi-?fi|wlan|ssid|network")


def clean(text, limit=110):
    """Log text that is safe to show: nothing after "password" (or psk/pmk), no quoted
    strings (network names are quoted), no control characters, and short."""
    text = "".join(c if c.isprintable() else " " for c in text).strip()
    text = _PW.sub(lambda m: m.group(1) + " [cut]", text)
    text = _QUOTED.sub('"..."', text)
    if len(text) > limit:
        text = text[:limit - 3] + "..."
    return text


# ---------------------------------------------------------------------------------------
# Reading a report
# ---------------------------------------------------------------------------------------
def _decode(b):
    return b.decode("utf-8", "replace").replace("\r\n", "\n")


def read_files(path):
    """{relative name: text} from a report .tar.gz, a folder or one file."""
    p = Path(path)
    files = {}
    if p.is_dir():
        for f in sorted(p.rglob("*")):
            if f.is_file() and f.stat().st_size <= MAX_MEMBER:
                files[f.relative_to(p).as_posix()] = _decode(f.read_bytes())
        return files
    if p.name.endswith((".tar.gz", ".tgz")) and tarfile.is_tarfile(str(p)):
        with tarfile.open(str(p), "r:gz") as t:
            for m in t.getmembers():  # read in memory: nothing is extracted to disk
                if not m.isfile() or m.size > MAX_MEMBER:
                    continue
                name = m.name.split("/", 1)[1] if "/" in m.name else m.name
                fh = t.extractfile(m)
                if fh is not None:
                    files[name] = _decode(fh.read())
        return files
    files[p.name] = _decode(p.read_bytes())
    return files


def parts_from(files, single_name=None):
    """{part: [(file name, text), ...]}"""
    if single_name is not None:
        return {SINGLE.get(single_name, "hv"): [(single_name, files[single_name])]}
    out = {}
    for part, groups in PARTS.items():
        for g in groups:
            seg = [(n, files[n]) for n in g if n in files]
            if seg:
                out[part] = seg
                break
    return out


# ---------------------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------------------
class Part:
    """One part of the report (hv.log, summary.txt, ...): its files, with memoised
    searches (a 64 MB hv.log takes about 50 ms per pattern)."""

    def __init__(self, segs):
        self.segs = segs or []
        self.text = any(t.strip() for _, t in self.segs)
        self._first, self._count = {}, {}

    def first(self, rx):
        if rx not in self._first:
            self._first[rx] = None
            for name, text in self.segs:
                m = rx.search(text)
                if m:
                    self._first[rx] = (name, text.count("\n", 0, m.start()) + 1, m)
                    break
        return self._first[rx]

    def count(self, rx):
        if rx not in self._count:
            self._count[rx] = (sum(1 for _, text in self.segs for _ in rx.finditer(text))
                               if self.first(rx) else 0)
        return self._count[rx]

    def has(self, rx):
        return self.first(rx) is not None


_RX = {}


def rx(p):
    if p not in _RX:
        _RX[p] = re.compile(p, re.M)
    return _RX[p]


def _fill(msg, m):
    if m is None:
        return msg
    for i, g in enumerate(m.groups(), 1):
        msg = msg.replace("{%d}" % i, clean(g or "", 60))
    return msg


def _next(rule, hv, m):
    n = rule["next"]
    if isinstance(n, list):
        for cond, text in n:
            if cond is None or hv.has(rx(cond)):
                return text
        return ""
    return _fill(n, m)


def _line(m):
    """The whole log line a match is on."""
    s = m.string
    b = s.rfind("\n", 0, m.start()) + 1
    e = s.find("\n", m.start())
    return s[b:e if e >= 0 else len(s)]


def _finding(r, idx, hv, where, m, n):
    f = dict(id=r["id"], verdict=r["verdict"], sub=r["sub"], group=GROUP.get(r["sub"], 2),
             order=idx, message=_fill(r["msg"], m), next=_next(r, hv, m), src=r["src"], count=n)
    if where:
        f["where"] = "%s:%d" % (where[0], where[1])
        line = _line(where[2])
        if r["show"] and line.strip() and not _NET.search(line):
            f["evidence"] = clean(line)
    return f


def evaluate(parts, P=None):
    """Run the catalogue over the parts. Returns the list of findings, in catalogue order."""
    P = P if P is not None else {k: Part(v) for k, v in parts.items()}
    empty = Part([])
    hv = P.get("hv", empty)
    findings = []
    for idx, r in enumerate(RULES):
        if r["part"] == "input" and hv.text:
            continue  # input.txt is made from hv.log: hv.log's own rules cover it
        part = P.get(r["part"], empty)
        if not part.text:
            continue
        if r["unless"] and part.has(rx(r["unless"])):
            continue
        if r["each"] and r["kind"] == "match":
            for name, text in part.segs:
                for m in list(rx(r["pattern"]).finditer(text))[:6]:
                    findings.append(_finding(r, idx, hv, (name, text.count("\n", 0, m.start()) + 1,
                                                          m), m, 1))
            continue
        hit = part.first(rx(r["pattern"]))
        if r["kind"] == "match":
            if not hit or (r["when"] and not part.has(rx(r["when"]))):
                continue
            where, m, n = hit, hit[2], part.count(rx(r["pattern"]))
        elif r["kind"] == "expect":
            if hit:
                continue
            cond = part.first(rx(r["when"])) if r["when"] else None
            if r["when"] and not cond:
                continue
            where, m, n = cond, None, 0
        else:  # min
            n = part.count(rx(r["pattern"]))
            if not hit or n >= r["min_count"]:
                continue
            where, m = hit, None
        findings.append(_finding(r, idx, hv, where, m, n))
    return findings


def builtin(parts, findings, hv):
    """Checks that are not one log line: an empty log, and crashes with experimental
    switches on."""
    extra = []
    if "hv" in parts and not hv.text:
        extra.append(dict(id="empty-log", verdict=FAIL, sub="boot", group=1, order=-1,
                          message="hv.log is empty: the run never started (Air not at "
                                  "\"Running proxy...\", or run_uefi.py did not start)",
                          next="j613 doctor; j613 again", src="", count=0,
                          where=parts["hv"][0][0]))
    if any(f["group"] == 0 and f["verdict"] == FAIL for f in findings):
        offs = []
        for pat, cmd in EXPERIMENTAL:
            if hv.has(rx(pat)) and cmd not in offs:
                offs.append(cmd)
        if offs:
            extra.append(dict(id="crash-switches", verdict=WARN, sub="crash", group=0, order=-1,
                              message="it crashed with experimental switches on: "
                                      + ", ".join(o.split()[1] for o in offs),
                              next="; ".join(offs + ["j613 again"]), src="", count=0))
    return extra


# ---------------------------------------------------------------------------------------
# Switches, build, the report as a whole
# ---------------------------------------------------------------------------------------
_STATUS_SKIP = re.compile(r"(?i)^(next build|watcher|wi-?fi (net|fw))")
_STATUS_LINE = re.compile(r"^([A-Za-z][A-Za-z0-9 -]*?)\s*:\s*(.*)$")


def switches_from_status(parts):
    """The status part's switches that are not at their default, as 'name value'."""
    out = []
    for _, text in parts.get("status", []):
        for line in text.splitlines():
            m = _STATUS_LINE.match(line.strip())
            if not m or _STATUS_SKIP.match(m.group(1)):
                continue
            name, val = m.group(1).strip(), m.group(2).strip()
            if re.search(r"(?i)\bnets?\b|ssid|password", name):
                continue  # never a network name
            low = val.lower()
            if name == "MTP" and low == "on":
                continue
            if low.startswith(("off", "real time", "normal")):
                continue
            out.append("%s %s" % (name.lower(), clean(re.sub(r"\s*\(.*$", "", val), 30)))
    return out


def build_line(parts):
    for _, text in parts.get("repo", []):
        m = re.search(r"\{.*?\}", text.split("--- installed build", 1)[-1], re.S)
        if m:
            try:
                man = json.loads(m.group(0))
                return "m1n1 %s mu %s root %s%s" % (
                    man.get("m1n1_windows_commit", "?")[:7], man.get("mu_commit", "?")[:7],
                    man.get("root_commit", "?")[:7], " (dirty)" if man.get("source_dirty") else "")
            except ValueError:
                pass
    for _, text in parts.get("summary", []):
        m = re.search(r"^J613 run \S+\s*\|\s*(.*)$", text, re.M)
        if m:
            return clean(m.group(1), 60)
    return ""


def next_steps(findings):
    """The findings' next steps, one step per line, deduplicated, in priority order;
    `j613 again` and "send the report to Claude" come last (after every switch change)."""
    steps = []
    for f in findings:
        for step in (f["next"] or "").split("; "):
            step = step.strip()
            if step and step not in steps:
                steps.append(step)
    tail = [x for x in ("j613 again", SEND) if x in steps]
    return [x for x in steps if x not in tail] + tail


def triage(path):
    """The whole result as a dict (what --json prints)."""
    files = read_files(path)
    one = None
    p = Path(path)
    if p.is_file() and not p.name.endswith((".tar.gz", ".tgz")):
        one = p.name
    parts = parts_from(files, one)
    P = {k: Part(v) for k, v in parts.items()}
    findings = evaluate(parts, P)
    findings = builtin(parts, findings, P.get("hv", Part([]))) + findings
    vorder = {FAIL: 0, WARN: 1, OK: 2, INFO: 3}
    findings.sort(key=lambda f: (vorder[f["verdict"]], f["group"], f["order"]))
    probs = [f for f in findings if f["verdict"] == FAIL]
    warns = [f for f in findings if f["verdict"] == WARN]
    extra = []
    if one is not None and parts.get("hv"):
        extra.append(dict(next="j613 collect (one report file for Claude)"))
    nexts = next_steps(probs + warns + extra)
    if not parts:
        verdict = "nothing to read in %s" % p.name
    elif not probs and not warns:
        verdict = "no problems found"
    else:
        verdict = ", ".join(x for x in (
            "%d problem%s" % (len(probs), "" if len(probs) == 1 else "s") if probs else "",
            "%d warning%s" % (len(warns), "" if len(warns) == 1 else "s") if warns else "") if x)
    if parts and not probs and not warns:
        nexts.insert(0, "nothing failed: the next step on the run sheet (docs/J613-TONIGHT.md)")
    hv_lines = sum(t.count("\n") for _, t in parts.get("hv", []))
    return dict(
        verdict=verdict, problems=len(probs), warnings=len(warns),
        source=p.name, parts=sorted(parts), hv_lines=hv_lines,
        run=clean("".join(t for _, t in parts.get("folder", [])).strip(), 60),
        build=build_line(parts),
        findings=[f for f in findings if f["verdict"] in (FAIL, WARN)],
        ok=[f["message"] for f in findings if f["verdict"] == OK],
        info=[f["message"] for f in findings if f["verdict"] == INFO and f["sub"] != "switch"],
        switches_status=switches_from_status(parts),
        switches_run=[f["message"] for f in findings if f["sub"] == "switch"],
        next=nexts[:8])


def format_text(res, verbose=False):
    out = ["j613 triage: " + res["verdict"]]
    src = "source: %s" % res["source"]
    if res["hv_lines"]:
        src += " (hv %d lines)" % res["hv_lines"]
    if res["run"]:
        src += ", run %s" % res["run"]
    out.append(src)
    if res["build"]:
        out.append("build : " + res["build"])
    for title, v in (("problems", FAIL), ("warnings", WARN)):
        items = [f for f in res["findings"] if f["verdict"] == v]
        if not items:
            continue
        out.append(title + ":")
        for f in items:
            n = " (x%d)" % f["count"] if f["count"] > 1 else ""
            w = "  [%s]" % f["where"] if f.get("where") else ""
            out.append("  - %-8s %s%s%s" % (f["sub"], f["message"], n, w))
            if verbose and f.get("evidence"):
                out.append("             seen: " + f["evidence"])
    for label, items, sep in (("ok", res["ok"], "; "), ("note", res["info"], "; "),
                              ("switches (status)", res["switches_status"], ", "),
                              ("switches (this run)", res["switches_run"], ", ")):
        if items:
            out.extend(textwrap.wrap(label + ": " + sep.join(items), 96,
                                     subsequent_indent="    ", break_on_hyphens=False))
    if res["next"]:
        out.append("next:")
        for i, n in enumerate(res["next"], 1):
            out.append("  %d. %s" % (i, n))
    return "\n".join(out)


def default_source(repo=ROOT):
    d = Path(os.environ.get("J613_COLLECT_DIR") or Path.home() / "Desktop")
    reports = sorted(d.glob("j613-report-*.tar.gz"), key=lambda f: f.stat().st_mtime)
    if reports:
        return reports[-1]
    hv = Path(repo) / "hv.log"
    return hv if hv.exists() else None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="j613 triage", description=__doc__.split("\n\n")[0])
    ap.add_argument("file", nargs="?", help="report .tar.gz, its folder, a runs/<time> folder "
                    "or a log file (default: the newest ~/Desktop/j613-report-*.tar.gz, "
                    "else hv.log)")
    ap.add_argument("--json", action="store_true", help="one JSON object (for Claude)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="show the first log line of each problem (cleaned)")
    ap.add_argument("--rules", action="store_true", help="list the rule catalogue")
    a = ap.parse_args(argv)
    if a.rules:
        for r in RULES:
            print("%-18s %-8s %-4s %s  [%s]" % (r["id"], r["sub"], r["verdict"], r["msg"],
                                                 r["src"]))
        return 0
    src = Path(a.file) if a.file else default_source()
    if src is None or not src.exists():
        print("j613 triage: nothing to read (%s): run j613 collect first, or name a file"
              % (src or "no ~/Desktop/j613-report-*.tar.gz and no hv.log"), file=sys.stderr)
        return 2
    res = triage(src)
    hv = ROOT / "hv.log"
    if not a.file and src != hv and hv.exists() and hv.stat().st_mtime > src.stat().st_mtime + 60:
        res["next"].append("hv.log is newer than this report: j613 triage hv.log")
    if a.json:
        print(json.dumps(res, indent=1, sort_keys=True))
    else:
        print(format_text(res, a.verbose))
    return 1 if res["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
