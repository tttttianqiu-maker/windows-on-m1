# J613 round 4: bug hunt over the round-3 merges

Agent `bughunt`, 2026-12-08, branch `r4/bughunt` (root, m1n1_windows, mu).
Goal: build 58 must not crash at boot with every new switch off.
Nothing here has run on hardware.

## Sources inspected

- m1n1_windows: the round-3 merges since 0d46666, read with `git show --cc`.
  Read in full: hv.c (hv_init, hv_start, hv_tick), proxy.c/proxy.h with
  proxy.py, smc.c and every smc_init caller, rtkit.c, hv_mtp.c, hv_pmp.c,
  hv_dchid.c (AVHD page), hv_lid.c, hv_cpufreq.c, cpufreq.c, hv_sensors.c,
  hv_battery.c, hv_display.c, display.c, dcp.c, dcp_iboot.c, mcc.c,
  mcc_check.c, chickens.c, firmware.c, usb.c, hv_usbio.c, bt_pci_probe.c,
  hv_fb_mirror.c, startup.c, memory.c.
- Root: scripts/j613 (`bash -n`, duplicate case labels), run_uefi.py,
  tools/, tests/ (duplicate test names), the AppleMtpInput palm-option
  changes (MSVC /W4 rules).
- mu: the J613 platform, read only (SMBIOS strings, SILICON_PLATFORM).
- Reference: aura 416c096b src/mcc.c:424-427 (MIT AND GPL-2.0-only; facts
  only) and upstream m1n1 src/mcc.c, which both build the T8122 TZ window
  as `start |= ram_base`.

## Fixed (with a host test each)

1. **MCC TZ window decode** (m1n1 a67d1723f3ecc24e9b964640cd34879a0d7728ee,
   src/mcc_check.c:63-64). The port added the DRAM base to the register
   value (`dram_base + (reg << 12)`). Upstream and aura OR it in. On T8122
   the register holds the absolute page number (base bits included), so the
   add put every window 1 TiB too high. Each window was then judged
   "outside DRAM", and the code fell back to the ADT list. The fallback
   still unmapped iBoot's carveouts, so this was not a crash, but the MCC
   path never ran. Test: tests/mcc_check_test.c, new assertion with an
   absolute page number. It fails on the old code and passes now.
2. **Guarded AMCC reads in mcc_report()** (m1n1
   59eeea0d194d4093a772aa9f5f522021efa6a67c, src/mcc.c:565, 620). The
   T8122 report runs on every boot and reads the AMCC RO-region lock
   registers. These reads now go through exc_guard (GUARD_MARK |
   GUARD_SILENT), as hv_display.c does. On a synchronous fault the report
   stops and prints `MCC: AMCCn plane p <reg> read faulted`. This is
   defensive: there is no evidence that the reads fault. An asynchronous
   SError would still not be caught.

3. **Memory kept after an RTKit boot timeout** (m1n1
   4021de0a5542dd7e5d44ccd3e91be55d6d926c00, CHG-20261208-112). rtkit_boot()
   starts the coprocessor and answers its buffer requests during the power-on
   wait. Since round 3 that wait gives up after 10 s (rtkit.c:707). After it
   gave up, MTP (hv_mtp.c:138-154), SMC, DCP and NVMe freed those buffers and
   shut the DART/IOVA/SART down while the firmware could still be writing to
   them. That is DMA into freed memory, which can cause SErrors. Before round
   3, rtkit_boot hung here instead.
   - Now rtkit_boot_keeps_dma() reports such a failure: a timeout, or a
     recv/send error in the wait without a crash.
   - Those callers then keep everything, log one line, and do not boot that
     coprocessor again in this m1n1 run.
   - NVMe's ensure_shutdown path still resets ANS, as before, and frees
     nothing.
   - Failures before the wait (no buffer handed out yet) and crashes keep the
     old free path.
   - The decision is in src/rtkit_boot_policy.h, tested by
     tests/rtkit_boot_policy_test.c.
   - Log line: `<dev>: RTKit boot timed out; buffers kept (coprocessor may
     still run)`, where `<dev>` is hv_mtp, SMC, dcp or nvme.
   - Not covered: SMC failures after a successful boot (endpoint start,
     INITIALIZE) still free, as upstream does.
4. **PMP timeout: kept at 10 s.** PMP never freed anything after its start
   (hv_pmp.c:750 only marks it FAILED), so the short timeout is not a memory
   problem for PMP. Linux waits 20 s (hv_pmp.c:37). For PMP, 20 s would be
   safer: the start cannot be undone, so giving up on firmware that needs 10
   to 20 s means a reboot. Waiting longer only costs 10 more seconds of
   hv_start in the failure case. Not changed, as asked. Unverified how long
   the J613's PMP firmware really takes.

## Doubts (not changed)

- dcp.c:218: when rtkit_boot fails, the code jumps to out_iovad and the
  rtkit is never freed (a leak). Upstream has the same code. DCP is not on
  the default path.
- mcc.c:314: when the MCC windows do not cover the ADT list, only the ADT
  list is unmapped and the valid MCC windows stay mapped. A union would be
  safer. Unverified whether this case ever happens on this Air.
- startup.c:154: the fallback for a zero mem_size_actual hard-codes the M1
  DRAM base 0x800000000, which would be wrong on T8122. The code is
  identical upstream, and it runs only when iBoot passes a zero
  mem_size_actual. Unverified for the J613's iBoot: check the
  `mem_size_act:` line in hv.log. If it prints non-zero, this branch is
  unreachable.
- firmware.c: the 14.8.3 stub shares 14.7's iBoot string, so it is now
  detected as 14.7 instead of unknown. dcp_iboot.c:286 then takes the
  v13_3 swap path (DCP path only, which is not the default). cpufreq.c
  cpufreq_fixup (main.c:200) now reads CLUSTER_PSTATE on T8122. That is a
  read only; it writes nothing for an OS version newer than 13.3.
- bt_pci_probe.c:47-51: BAR sizing writes 0xffffffff and then restores
  the value, so this probe is not strictly read-only (opt-in, `j613 usbio`).
- display.c:774: `chip_id <= T8112` also matches T6xxx. Not relevant to
  the J613.

## Ruled out (fine)

- hv_start order: hv_pmp_start (does nothing when off), then hv_mtp_init,
  then hv_dchid_init. The new polls in hv_tick do nothing when their
  switch is off.
- Proxy opcodes 0xc26-0xc2c match between proxy.c and proxy.py. The
  merges did not cause any case fallthrough. The only
  -Wimplicit-fallthrough warnings are old, intended ones.
- SMC: every smc_init has a matching smc_shutdown, error paths included
  (dcp.c, hv_battery.c, hv_dchid.c, hv_j613_rtc_hw.c, hv_lid.c,
  hv_sensors.c, wlan.c). Kept sessions are closed with smc_close_kept. All
  SMC users run on the tick CPU or the proxy CPU, and the lock is
  recursive per CPU.
- AVHD page: core 0x000-0x050, BATT 0x100, LID 0x180, SENS 0x200-0x258,
  CPUFREQ 0x280-0x2cc, DESC 0x400, REPORT 0x800. No register ranges
  overlap.
- With their switches off, cpufreq, sensors, lid, PMP, display (op 1 is
  ADT-only) and the M3 tuning (mask 0) do nothing.
- Job 2: these were already handled for T8122 in earlier rounds:
  hv_irq_routes, the ADT_EL2 base (hv.c:512) and the MPIDRs. Mu's
  SILICON_PLATFORM has no C readers.

## Hardware check (build 58, all switches off)

1. Run `j613 go`.
2. Run `grep -E "mem_size_act|MCC:|Unmapping|read faulted|buffers kept" hv.log`.
3. Pass: a non-zero `mem_size_act:`, the line `MCC: TZ windows cover iBoot's
   ADT TZ carveouts`, `MMU: Unmapping TZn region at 0x103f...` lines, and no
   `outside DRAM` or `read faulted` lines.
4. Fail: `TZn region ... is outside DRAM` (the decode is still wrong),
   `read faulted` (keep the guard and send the log), `buffers kept` (a coprocessor did not power on within 10 s: send the log), or `mem_size_act: 0x0`
   (see startup.c:154 above).
