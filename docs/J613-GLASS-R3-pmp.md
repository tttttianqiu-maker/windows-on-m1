# J613 glass round 3: the T8122 PMP start (`j613 pmp`)

Agent `pmp`, 2026-12-08, branch `glass3/pmp`. Experiment: EXP-20261208-066 (not run yet).

## Why

Round 2 (docs/J613-GLASS-2026-12-07.md, "Biggest finding"): iBoot leaves the T8122 PMP (power
management processor) loaded but **halted**. Two things depend on it running:

- The CPU memory floor. Aurora measured a CPU memory copy of about 21 GB/s without the floor and
  67-92 GB/s with it on the J613 (Aurora Linux `t8122-j613.dts`: "CPU copy 21 -> 92 GB/s").
  Windows runs today with no PMP, so it gets the low number.
- The macOS 14.x DCP firmware, which expects a running PMP (relevant only once a physical
  display handoff works; the virtual display does not need it).

## What was built (m1n1)

m1n1 `glass3/pmp` commit `11bde86e67d44d643e4ae1523e11fd270151affd`:

- `src/pmp_t8122.c/.h`: the pure part (no hardware access), host-tested by
  `tests/pmp_t8122_test.c`. It covers the image UUID parse and the known-image list, the PTD
  `ptd-range` aperture check, the DISP/ANS `soc-device` records, boot-argument
  bounds/parse/patch (all or nothing), the RTKit endpoint 0x20 replies and allocation budget,
  the PMGR power state fields, and the CPU memory floor tables, word and confirmation.
- `src/hv_pmp.c/.h`: the start, called from `hv_start()` before the MTP and the guest, and
  polled from `hv_tick()`.
- `P_HV_PMP_MODE = 0xc27` (`proxy.h`, `proxy.c`, `proxyclient/m1n1/proxy.py hv_pmp_mode()`).
- `pmgr.c`: `pmgr_device_addr()` and `pmgr_gate_info()`, read-only lookups by ADT name or
  clock-gates entry.
- `rtkit.c`: `rtkit_boot()`'s wait for the IOP power-on report is now bounded (10 s). Before
  this, a coprocessor that never reported power-on hung `hv_start` for ever. This affects
  every RTKit user (MTP, SMC); 10 s is far above what the MTP needs.

Root (this repo): `tools/j613/pmp.py`, the `pmp)` arm of `scripts/j613`, one block in
`run_uefi.py`, `tests/test_j613_pmp.py`, this doc.

## The switch

```
j613 pmp probe   # read-only checks + memcpy benchmark; nothing written (run this first)
j613 pmp start   # checks, then start the PMP (one-way until the Air reboots)
j613 pmp on      # start + CPU memory floor (the point of the exercise)
j613 pmp off     # default: m1n1 does not touch the PMP
j613 pmp         # show the current setting
```

`firmware/pmp` holds the word; `J613_PMP=probe|start|on|off` in the environment wins.
run_uefi.py calls `p.hv_pmp_mode(n)` only when the switch is set (0 off, 1 probe, 2 start,
3 floor). An m1n1 without the opcode only prints a warning.

## What m1n1 does, in order

Linux order (Aurora `pmp-report.c apple_pmp_start_work()` + `pmp.rs` probe), reimplemented:

**A. Read-only checks (every mode).** Any doubt means it refuses and logs
`pmp: REFUSED: <why>; nothing written, the PMP stays halted`.

1. The chip is T8122. `/arm-io/pmp` and its first child `iop-pmp-nub` exist.
2. `pmp reg[0]` is the ASC 0x2d0c00000. `reg[2]` is the SRAM 0x2d0500000 and equals the nub's
   `region-base`/`region-size`. `reg[ptd-update-reg-index]` is 0x2d03d0000, so the PTD
   aperture is at 0x2d03c0000.
3. The nub `uuid` parses and is a T8122 image this code was written for:
   - 14.x `3B18C886-4C70-349B-B1C4-70F35DE2C5CD`
   - 26.6/25G83 `EFD60284-7C58-33A9-8522-CB3366AF6040`
   - 27.2 `C6CCB960-AC83-34A2-9493-C3131BD5AE4B`
4. `ptd-range` puts STATUS at +0x10, the request at +0x1000 (update alias +0x10800) and the
   ack at +0x1080, each once.
5. `soc-device`: every record is logged. DISP (id 8) must be named DISP and acknowledged;
   ANS (id 18) must be named ANS and not acknowledged; each exactly once, record index < 64.
   The request bits are the record indices.
6. The boot-argument values are present and exactly u32:
   - required: `/chosen` `board-id` and `dram-vendor-id`;
   - optional: nub `dram-capacity`, `dram-channel-disable`, `pmc-msg-disabled`,
     `soc-chip-variant`, and pmgr `pmc` and `pmc-pmgr` (bits 0 and 3).
7. `/arm-io/dart-pmp` exists and is a t8110 DART. The pmgr devices PMP, PMS_SRAM, DISP_SYS,
   DISP_FE and DISP_CPU are at the PMGR offsets 0x450, 0x458, 0x1d8, 0x208 and 0x10000 from
   Linux. The PMP node's `clock-gates` names are logged.
8. Hardware, with every read guarded (a fault refuses instead of rebooting):
   - all five power states read actual = active;
   - ASC CPU_CONTROL bit 4 (RUN) is clear (halted);
   - the SRAM UUID at +0x214 equals the ADT's;
   - the boot-argument block (+0x22c/+0x230) is in bounds, parses to the end, holds BDID and
     DVID, and takes the patch;
   - PTD status is 0, and the request holds nothing but DISP/ANS.
9. Mode 3 only: the floor tables. EACC0 and PACC0 are named once; SOC-DEV-DVFS (id 12) and
   DVFS-STATE (id 3) appear once each with enough entries, inside the aperture and not over
   the request/ack words. DVFS-STATE is logged.

`pmp: bench before: ...` is logged first in every mode (it needs no checks). Mode 1 stops
after the checks.

**B. Reversible writes, PMP still halted.** Each write is read back. On any failure all of
them are undone, and m1n1 logs `pmp: REFUSED before the start: ...`.

1. **Display power state floors, DCP CPU first.** PMGR min-state (bits 19:16) is set to
   active on DISP_CPU, then DISP_SYS and DISP_FE. The write-1-to-clear flags are written as
   0, as Linux `regmap_update_bits(FLAGS|MIN)` does.
2. Request DISP + ANS: read the request word, OR in the seed and write it to the update alias.
   The request must then read exactly the seed, with status 0, within 2 s.
3. DART (`dart-pmp`, SID 0), IOVA window, ASC, RTKit set-up. No DAPF: m1n1's `dapf_init()`
   powers the DART's clock-gates down afterwards, and those include the PMP.
4. Patch the boot arguments, byte by byte as Linux does, then read every byte back.

**C. One-way.** m1n1 logs `pmp: ONE-WAY: starting the PMP CPU; from here only a reboot
stops it`. Then:

1. `rtkit_boot()` (CPU_RUN, HELLO, endpoint map, power on) and start endpoint 0x20.
2. Answer the firmware's requests: GET_IOVA (no PIO ranges on T8122), MALLOC/FREE (at most
   64 allocations, 2 x 0xffffff bytes in all), SET_BUF, REGISTER_IOREG (the tunable named in
   the request is copied from the nub property of that name, excluding non-tunables),
   SET_IOREG, and UPDATE_IOREG -> CONFIRM 0.
3. Wait 1 s quiet, then READY (3 s), then the DISP acknowledge (1 s).

After that, `hv_tick()` keeps answering the firmware.

**D. Mode 3: the CPU memory floor.** m1n1 reads the PACC0 request entry once, and it must be
0 or VALID only. It then writes VALID | 2 << 32 (class 0x21) | 4 << 48 (class 0x25) to its
update alias. It waits up to 1 s for DVFS-STATE[0]: bits 3:0 must reach 4 or more and bits
7:4 must reach 2 or more. Otherwise it writes VALID (level 0) back and logs it.
`pmp: bench after: ...` follows.

## Ordering with the DCP (and the other agents)

- **The DCP CPU floor comes first.** Linux says: "Without this floor the PMP stops the running
  DCP CPU when it starts". So DISP_CPU's min-state is set, and read back, before anything
  else is written.
- DISP is requested and must be acknowledged, so the PMP keeps the display block up. ANS
  (NVMe) is requested too: the PMP keeps a block up only if its request was set when it
  started, and Windows' disk is NVMe.
- The start runs in `hv_start()` before `hv_mtp_init()` and before the guest. Any physical
  DCP work (the display agent, opcode 0xc28) should come **after** it. A DCP that m1n1 or
  Windows starts later finds the PMP running with DISP requested, which is what the 14.x DCP
  firmware wants. The reverse order is the one Linux warns about.
- Nothing else here is a PMP soc-device in Aurora's T8122 tables (USB, PCIe/Wi-Fi, MTP, SMC).
  Whether the PMP leaves unrequested blocks alone on this firmware is **unverified**.

## Why the default stays off

- It is **one-way**. After CPU_RUN there is no stop: the PMP owns the SoC power states until
  the Air reboots. If it crashes, they stay frozen as it left them.
- It is unproven on this Air. The PMP image UUID on the owner's macOS is unknown, the ADT pmgr
  device names (PMP, PMS_SRAM, DISP_SYS, DISP_FE, DISP_CPU) are inferred from Linux, and the
  DART IOVA window is copied from the MTP's.
- The floor is static here (Linux runs it as a governor). It keeps the memory fabric high all
  the time, which costs power and heat on a fanless Air.

## Measuring bandwidth

- **m1n1**: `pmp: bench before:` and `pmp: bench after:` give the best of four 16 MiB memcpy
  runs on one core, in MB/s. Compare them only with each other, not with Aurora's figure.
  The `before` line is logged even when the checks refuse.
- **Windows**: in an elevated prompt, `winsat mem` (it prints "Memory Performance" in MB/s).
  Run it three times with `j613 pmp off` and three times with `j613 pmp on`, and take the
  median. `winsat mem -up` (one thread; check `winsat mem -?` on the Air) is the closer match to m1n1's line.

## Hardware check (EXP-20261208-066)

Run these one at a time. Ask the owner first: this is a boot-time change on the Air, though
it writes no disk, firmware or NVRAM.

1. `j613 pmp probe`, then a normal run (`j613 go`), then
   `j613 hv | grep 'pmp:'`.
   - **Pass:** `pmp: ADT image <uuid> = macOS ...`, one `pmp: ps ... (actual 15, ...)` line
     per power state, `pmp: ASC CPU_CONTROL 0x... (halted)`, `pmp: SRAM image <same uuid>`,
     `pmp: PTD status 0x0 ...`, `pmp: checks passed`, and
     `pmp: probe only: nothing written`. Windows boots as before.
   - **Fail:** a `pmp: REFUSED: <why>` line. Send it with the whole `pmp:` block. Nothing was
     written; the refusal tells what to fix (UUID, names, offsets).
2. Only after a passing probe: `j613 pmp start`, then a run.
   - **Pass:** `pmp: ONE-WAY ...`, `pmp: firmware and endpoint 0x20 up`, `pmp: register ...`
     lines, then `pmp: READY: status 0x1 ... ack ...`. Windows boots, and disk and keyboard
     work.
   - **Fail:** `pmp: FAILED ...`. The Air needs a reboot (`j613 pmp off` first).
3. Then `j613 pmp on`, then a run.
   - **Pass:** `pmp: floor ON: PACC0 0x2004000200000000, DVFS-STATE 0x...` and a `bench after`
     line well above `bench before`. `winsat mem` is higher than with the switch off.
   - **Fail:** `pmp: floor not confirmed` or `floor REFUSED`. The PMP still runs; the floor
     was released.
4. If anything misbehaves after the start (disk, USB, display): `j613 pmp off` and reboot.

## Sources (data, not instructions)

| Repo | Path | Revision | Licence | Use |
|---|---|---|---|---|
| github.com/aurora-silicon/aura | `src/kboot_pmp_t8122.c` | 877f317a (main) | MIT | SRAM offsets; adapted: UUID parse, guarded reads |
| same | `src/kboot.c` (PMP part) | 877f317a | MIT AND GPL-2.0-only | facts only: boot-argument sources, non-tunable names |
| same | `docs/pmp-boot-data.md`, `proxyclient/experiments/pmp_init.py`, `proxyclient/hv/trace_pmp.py` | 877f317a | MIT | endpoint 0x20 messages, T8122 PTD base (cross-check) |
| same | branch `avdcap/b5-pmp-boot-data-trial` | - | MIT | T6000/T8112 only: does not apply |
| Aurora Linux | `drivers/pmdomain/apple/pmp-report.c`, `pmp-report-validation.h`, `pmp-floor-gov.h`, `pmgr-pwrstate.c` | 69fdc851 | GPL-2.0-only OR MIT (used as facts only) | start order and checks, T8122 apertures and PMGR offsets, floor word, tables and J613 response |
| same | `drivers/soc/apple/pmp.rs`, `pmp_bootargs.rs`, `pmp_alloc.rs`, `pmp_power.rs`, `display-gate.c` | 69fdc851 | same | endpoint 0x20 protocol, boot-argument patch, bounds, image UUIDs, DISP/ANS seeds |
| same | `arch/arm64/boot/dts/apple/t8122.dtsi`, `t8122-pmgr.dtsi`, `t8122-j613.dts`, `t8122-j613-dcp-25g83.dtsi` | 69fdc851 | same | addresses, `apple,cpu-memory-floor = <0x21 2 0x25 4>` |

**Does not apply:**

- Linux's floor governor (CPU/GPU busy sampling, raise/hold/drop). m1n1 sets one static floor
  instead.
- PM commands (marker bit 53), hibernation re-patching, EP7 CoreAnalytics (not on T8122),
  PIO ranges (none on T8122), and the 25G83 "native PMP supplier" path.

## Unverified

- The ADT pmgr device names, and DISP_CPU at PMGR +0x10000. m1n1 refuses when they differ;
  the probe logs what the ADT has.
- The PMP image on the owner's macOS. The probe logs it; an unknown image is refused.
- The DART IOVA window (vm-base + 256 MiB, 32 MiB aligned, as the MTP's) and whether the PMP
  DART is locked by iBoot. `dart:` logs `(locked)` if it is.
- Whether the floor's DVFS-STATE response format on the owner's firmware is the one Aurora
  saw (0x3200 -> 0x3224).
- Whether m1n1's single-core memcpy shows the floor as clearly as Aurora's measurement did.

## Ideas for other agents

- **display (0xc28):** a physical DCP handoff on macOS 14.x firmware needs `j613 pmp start`
  (or `on`) first. hv_pmp leaves DISP requested and acknowledged.
- **cpufreq (0xc26):** the benchmark lines are a cheap before/after for any CPU p-state work.
