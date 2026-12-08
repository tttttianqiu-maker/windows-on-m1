# J613 Glass round 3: CPU frequency scaling and thermal protection (agent cpufreq)

Date 2026-12-08. Branch `glass3/cpufreq` in the root repo and in `m1n1_windows/`.
Ledger CHG-20261208-50..52, experiment EXP-20261208-066. Proxy opcode 0xc26, AVHD block
+0x280. vINTID 70 is not used (nothing here needs an interrupt).

## Summary

- New switch `j613 cpu fixed|auto|off`, **off by default**. Off is exactly today: m1n1's
  `cpufreq_init()` refuses T8122 and the CPUs keep iBoot's clocks.
- `fixed` = the behaviour of the unmerged m1n1 364e33d (both clusters set once: E state 5 =
  2268 MHz, P state 6 = 2172 MHz). That code is now in the tree, but behind the switch.
- `auto` = `fixed`, then a governor in m1n1: each cluster's P-state follows the guest load
  (time each CPU spends in EL2's WFI for the guest) and is capped by the SMC CPU die
  temperatures (any sensor >= 95 C steps down, >= 105 C lowest state, hysteresis). SMC
  read-only, rate-limited, logged ("cpufreq:"), fail-safe to a low cap when sensors cannot
  be read. Read-only status on the AVHD page at +0x280.
- Needs a hardware run (below). Nothing was run on the Air.

## Sources inspected

| Repo, path | Revision | Licence | Used as |
|---|---|---|---|
| m1n1_windows branch `claude/project-thread-3mo34x`, commit 364e33d (src/cpufreq.c, cpufreq_state.c, tests/cpufreq_state_test.c) | 364e33d | MIT (port of upstream m1n1 59dd4575, MIT) | code, cherry-picked (m1n1 a8c4917) |
| aurora-silicon/aura `src/cpufreq.c` | 416c096b | MIT AND GPL-2.0-only | facts only (T8122 -> t6030 clusters, feature registers, 0x440f8 without APSC snooze, "a failed request leaves the state unknown") |
| aura `tests/python/test_cpufreq_payload_boost.py` | 416c096b | no SPDX header | facts only (boost is safe from T8103 on: no PMGR voltage control) |
| aurora-silicon/Glass `drivers/AppleCpuFreqPep/AppleCpuFreqCore.{c,h}` | ba7ea4b | MIT | thermal-ladder idea; SMC float -> deci-C conversion (reimplemented, cited in cpufreq_gov.c) |
| Glass `drivers/AppleCpuFreqPep/AppleCpuFreqPep.c`, `drivers/AppleCpuFreq/*` | ba7ea4b | MIT | read; not ported (see below) |
| aurora-silicon/mu `Silicon/Apple/AppleSiliconPkg/DeviceTree/t8122.dtsi` | 063c6b3 | GPL-2.0+ OR MIT | OPP tables (used under MIT): E 744..2748 MHz (levels 1..7), P 696..4056 MHz (1..20); cpufreq@210e20000/211e20000 = cluster base + 0x20000 |
| aurora-silicon/linux `arch/arm64/boot/dts/apple/t8122-j613-j615.dtsi` | 69fdc85 | GPL-2.0+ OR MIT | facts: thermal zones per die sensor, trips passive 58 C, control 95 C (hysteresis 2 C), critical 110 C, 500 ms polling, sustainable power 6 W, E capped at state 3 under control |
| aurora-silicon/linux `arch/arm64/boot/dts/apple/t8122.dtsi` (smc_hwmon) | 69fdc85 | GPL-2.0+ OR MIT | facts: CPU die keys Te05 Te0P Tp05 Tp0L Tp0b Tp0r; PMP fast die control holds the average at 100 C and the hottest sensor at 110 C (ADT iop-pmp-nub) |
| our mu `Platform/MacBookAirM3J613Pkg/AcpiTables/DSDT.asl` | tree | BSD-2-Clause-Patent | fact: `_LPI` is commented out, so Windows idles with plain WFI (which m1n1 traps) |

## What applies to J613 and what does not

- **364e33d (applies, ported, now opt-in).** Its T8122 table agrees with aura's (facts) and
  with upstream m1n1 59dd4575: clusters ECPU0 0x210e00000 / PCPU0 0x211e00000, APSC state 1,
  defaults 5 / 6, DESIRED1 field (bits 4:0) + SET (bit 25), wait for BUSY (bit 31), init write
  0x440f8 = 1 without the APSC snooze bit (0x200f8 bit 40), features ppt-thrtl 0x48400/0x48408,
  llc-thrtl 0x40270, amx-thrtl 0x40250, cpu-fixed-freq-pll-relock (each set only when the
  ADT pmgr lists the feature). As 364e33d had it, `cpufreq_init()` would have started
  succeeding on every J613 run, a new hardware variable without a switch. Here it does so
  only after `j613 cpu fixed|auto`.
- **Glass AppleCpuFreqPep (not ported).** A Windows PEP that writes the cluster P-state
  registers from Windows and reads the ADT through aura hypercalls. In this stack the
  hypervisor owns those registers and there is no ACPI device (`NTAS0031`) for it; two
  writers would fight. Its idea (thermal ladder with up/down hysteresis, SMC float keys) is
  what the m1n1 governor does instead. No T8122 profile exists there.
- **Glass AppleCpuFreq (not ported).** KMDF scaffold for the same ACPI device; same reason.
- **aura payload boost (not needed).** It raises the P cluster while m1n1 loads payloads; our
  payload load is the proxy, not CPU bound on the Air.
- **Linux power allocator above 58 C (not modelled).** The 58 C "passive" trip starts
  Linux's power-allocator (6 W budget); m1n1 has no power model. The governor uses only the
  control trip (95 C, 2 C hysteresis), the E cap of 3 under control, and an earlier
  critical step (105 C) before the 110 C critical trip and the PMP's own 110 C limit.
- **SMC thermal pressure key `mTPL` (not used).** Named by Aurora's hwmon node; its meaning is
  not documented there. Unverified, left for later.

## What was ported (commits)

m1n1_windows (branch glass3/cpufreq):
- a8c4917 `cpufreq: T8122 cluster tables from 364e33d, opt-in only` (CHG-20261208-50):
  364e33d's tables and decode, plus the gate (`cpufreq_set_t8122_opt_in`) and two cluster
  accessors for the governor.
- 626803b `hv_cpufreq: opt-in J613 CPU governor` (CHG-20261208-51): `src/cpufreq_gov.{c,h}`
  (pure decisions), `src/hv_cpufreq.{c,h}` (accounting, SMC, writes, log, AVHD block),
  `tests/cpufreq_gov_test.c`, proxy opcode, tick/WFI/PSCI/AVHD wiring.

root (branch glass3/cpufreq): submodule pointer, `run_uefi.py`, `scripts/j613` (`cpu` arm),
`tools/j613/cpu.py`, `tests/test_j613_cpufreq.py`, this doc (CHG-20261208-52).

## Register writes and their source facts

All writes are to the CPU cluster blocks, from the interruptible CPU (proxy call or
hypervisor tick). Nothing writes the SMC, NVRAM, firmware or boot files.

| When | Register | Write | Source |
|---|---|---|---|
| `cpufreq_init()` (fixed, auto), each cluster | base + 0x20020 CLUSTER_PSTATE | DESIRED1 = 1 (APSC state) + SET; wait BUSY clear (400 us) | upstream m1n1 59dd4575 via 364e33d; aura (facts) |
| same | feature registers 0x48400, 0x48408, 0x40270, 0x40250 bit 63; CLUSTER_PSTATE bit 42 | set or clear per ADT `/arm-io/pmgr` feature list | same |
| same | base + 0x440f8 | 1 (meaning unknown; no APSC snooze on T8122) | same; aura writes it alone for T6030..T6034/T8122 |
| same | CLUSTER_PSTATE | DESIRED1 = 5 (E) / 6 (P) + SET; wait BUSY | same; t8122.dtsi: 2268 / 2172 MHz |
| governor (auto), at most once per cluster per 50 ms | CLUSTER_PSTATE | DESIRED1 = 1..7 (E) / 1..20 (P) + SET; wait BUSY | t8122.dtsi opp-level = DESIRED1 value (Linux apple-soc-cpufreq for t8112-compatible clusters; Glass APPLE_CPUFREQ_PSTATE_*) |

A request whose BUSY bit does not clear in 400 us locks that cluster out of the governor
until reboot ("FAILED (BUSY stuck)"), as aura treats it (its state is then unknown).

SMC (auto only): `smc_read_exact(key, 4)` of the six die keys, as IEEE-754 binary32 bits
(Glass, Linux macsmc-hwmon "flt "), once at mode set and every 2 s, through one SMC session
kept booted for the governor's lifetime (`smc_keep_open`, the mechanism `j613 lid on` uses;
both share it, reference counted, the last `smc_close_kept` quiesces it). The governor drops
its reference on the next mode change, or at once when no die sensor answers, so the
endpoint is never left booted without a reader (EXP-20261108-045/046).

SMC concurrency (smc.c): all SMC users (hv_battery 60 s, hv_lid, the dchid GPIO pulses, the
governor) run from `hv_tick`, which runs on one CPU only (the interruptible CPU), and the
proxy-time users (wlan, dcp, RTC) before the guest; so today they never overlap. As cheap
insurance against a change of the tick CPU or a new caller elsewhere, smc.c now has one
session lock (m1n1's spinlock, recursive per CPU): `smc_init()` takes it and
`smc_shutdown()` drops it, and every command, key read/write and poll takes it per call, so
two CPUs can never boot or drive two RTKit instances on the one mailbox. A user that holds
a session (or the kept session) never waits on itself. Callers do not change.

## The governor (auto)

- **Load.** m1n1 already traps guest WFI on every CPU. Around EL2's own `wfi` (WFI trap,
  PSCI CPU_SUSPEND standby and shallow paths) it records the idle time per CPU; CPU_OFF
  counts as idle from then on. Every 50 ms the tick computes each started CPU's busy per
  mille and takes the busiest of each cluster (MPIDR Aff2 != 0 = P core, the same rule
  hv_psci.c uses when it builds MPIDRs from the ADT `cluster-type`). Unverified: Aff2 on
  T8122 (boot CPU MPIDR 0x10100 fits).
- **Decision** (`cpufreq_gov_load`): >= 85% busy -> the cap; otherwise the lowest OPP whose
  MHz covers cur_MHz * load / 70%. Up at once; down only after 3 windows (150 ms) that all
  wanted lower; over the cap -> down at once. A cluster with no started CPU goes to state 1.
- **Thermal** (`cpufreq_gov_thermal`, every 2 s): hottest of the six sensors.
  >= 95 C: P cap -2 states per sample, E cap 3 (then E steps down too once P is at 1);
  >= 105 C: both at state 1 until every sensor is < 100 C (a blind cycle never releases);
  93..95 C: caps held; < 93 C: caps +1 state per sample. Caps apply at once.
- **Fail safe**: caps E 3 (1476 MHz) / P 4 (1596 MHz) for good when no sensor answered at
  start (nothing to recover to); after 2 bad cycles in a row (any sensor that answered at
  start missing or outside 5..135 C) until 3 clean ones. A sensor that does answer hot still
  throttles during a bad cycle.
- **Read pause** (`cpufreq_gov_read_due` / `cpufreq_gov_read_done`): the six key reads (not
  a session boot: the session stays up) taking over 250 ms, or 30 bad cycles in a row, force
  the fail safe at once and pause the reads for 60 s, doubling per stop in a row up to
  10 min. A pause holds the caps, the fail safe and a critical state as they are. When the
  reads resume, 3 clean, timely reads lift the fail safe and reset the back-off; reads that
  stay slow keep it on (host-tested).
- **Not covered**: no power model, no GPU, no skin temperature; the PMP firmware's own die
  control (110 C) remains the hard limit (whether the PMP runs its loop under this m1n1 is
  unverified).

## Switches and log lines

`j613 cpu fixed|auto|off` writes `firmware/cpu` (`J613_CPU` overrides); `j613 cpu` prints
it. run_uefi.py calls `p.hv_cpufreq_mode()` (P_HV_CPUFREQ_MODE 0xc26) right before its own
`p.cpufreq_init()`, only when the switch is on; an older m1n1 only prints a warning.

| Line (hv.log, prefix `cpufreq:`) | Meaning |
|---|---|
| `T8122 clusters left at boot clocks (opt-in: j613 cpu fixed\|auto)` | off (default) |
| `fixed: cpufreq_init() sets E 5 (2268 MHz) and P 6 (2172 MHz) once` | fixed accepted |
| `sensor Te05 41.2 C` ... / `sensor X not usable (raw 0x...)` | auto: start probe |
| `auto: governor armed (load every 50 ms, 6/6 die sensors every 2000 ms, SMC read-only, session kept, open N us, reads M us)` | auto accepted (open = 0-ish when lid already keeps the session) |
| `fixed clocks at N s: E state 5 (raw ...) 2268 MHz, P state 6 ...` / `governor running at N s: ...` | first tick after the init |
| `E 2268 -> 744 MHz (load, load 12 per mille)` | the first 16 changes |
| `N s: E ... MHz load ..., P ... MHz load ..., hottest Tp0b 71.5 C, normal, caps E 2748 P 4056 MHz, K changes, sensors 0x3f/0x3f` | every 10 s |
| `thermal control (>= 95 C) at N s: ...`, `CRITICAL (>= 105 C) ...`, `thermal hold`, `thermal normal` | level changes |
| `FAIL SAFE at N s: die sensors read 0x.. of 0x..` / `fail safe lifted` | sensor reads |
| `SMC temperature reads took N us (> 250000): FAIL SAFE, reads paused for 60 s (stop 1), caps ...` / `30 bad SMC temperature reads in a row: FAIL SAFE, reads paused ...` | reads paused |
| `SMC temperature reads resume at N s (fail safe until 3 clean reads)` | pause over |
| `P cluster P-state a -> b FAILED (BUSY stuck)` | that cluster left alone |
| `clusters were not initialised (cpufreq_init failed, see above)` | init failed: nothing done |

AVHD status block (IPA 0x5300000000 + 0x280, u32 each, read-only, 0 while off): MAGIC "CPUF",
VERSION 1, MODE (mode | flags: running, fail safe, critical, control, hold, no thermal = reads
paused or no sensor), E/P MHz, E/P cap MHz, hottest deci-C, E/P load per mille, change count, sensor masks, six
temperatures, SEQ. AVHD VERSION stays 2. Reading it from Windows needs an IOCTL in
AppleMtpInput (it owns the device): left for a future tool.

## Hardware check for the owner

1. `j613 cpu fixed`, run as usual. Pass: the run prints `CPU frequency preflight: clusters
   raised to their configured performance states`, hv.log has `cpufreq: fixed clocks at ... E
   state 5 ... 2268 MHz, P state 6 ... 2172 MHz` and Windows boots as before. Fail: `Timed
   out waiting for cluster` or a crash -> `j613 cpu off`.
2. `j613 cpu auto`, run. Before Windows starts hv.log shows six `cpufreq: sensor ... C` lines
   with room-temperature-ish values (30..60 C) and `6/6 die sensors`. In Windows: idle a
   minute, then load all cores (e.g. two copies of `winsat cpu -encryption` or any
   benchmark) for 5 minutes, then idle again. `grep -a 'cpufreq:' hv.log | tail -40`.
   Pass: summaries show P near 696..1092 MHz at idle and 4056 MHz under load at first,
   hottest temperature rising, `thermal control` lines with falling caps if it reaches 95 C,
   hottest never at 105 C, no `FAILED`, no `FAIL SAFE`, Windows stable. Note the `slowest SMC
   temperature read` value.
3. If all six sensors are `not usable`, the key type assumption is wrong: the governor stays
   at the fail-safe cap (safe); send the raw values.
4. `j613 cpu off` after the test until the coordinator decides on a default.

## Unverified

- SMC die keys read as float32 bits on J613 (Glass and Linux say so for other Macs).
- MPIDR Aff2 marks P cores on T8122.
- iBoot's own clocks on J613 (so whether `fixed` is faster or slower than `off`):
  `cpufreq_print_state` is not called on the proxy path; the `governor running` line shows
  the state after the init only.
- How long the six key reads take on the kept session (logged as `slowest SMC temperature
  read`; the session open time is in the `governor armed` line).
- Whether the PMP runs its fast die control under m1n1.

## Notes for the coordinator / other agents

- `j613 status`, `j613 collect` and `j613 input` do not show the cpu switch yet (edits kept to
  the one `cpu` arm): a status line `cpu : fixed|auto (experimental)` and a `cpufreq:` grep in
  collect would help.
- Standalone boot: no config key yet; `cpufreq_init()` keeps failing there (boot clocks).
  A key in hv_j613_config.c calling `hv_cpufreq_set_mode()` before the PLATFORM stage would
  enable it once a hardware run passes.
- Mu: nothing needed (Windows has no _PSS/_CPC and should not get them while m1n1 owns the
  clusters).
- Root `tests/test_j613_standalone_config.py::test_example_names_every_switch_the_parser_knows`
  fails on this branch's base already (`usb_tunables`, from m1n1 0d46666), not from this work.
