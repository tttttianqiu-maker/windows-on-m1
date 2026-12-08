# J613 Glass round 3: the physical display and the GPU

Agent `display`, 2026-12-08, branch `glass3/display` (root, `m1n1_windows/`), ledger
CHG-20261208-30..34, experiment EXP-20261208-066 (not yet run), proxy opcode 0xc28.

## Sources

| Repo | Path | Revision | Licence | Use |
|---|---|---|---|---|
| aurora-silicon/aura | src/kboot_display_handoff.c, tests/t8122_display_host.c | 416c096b (main; the brief named 877f317a, the clone's HEAD is 416c096bad67) | MIT AND GPL-2.0-only | facts only |
| aurora-silicon/aura | src/t8122_25g83.h, src/kboot_gpu_t8122.c, src/kboot_gpu_t8122_power.c, src/kboot_pmp_t8122.c, src/s2r_dcp_pkt.c | 416c096b | MIT | facts (DCP UUID table, GPU ADT property list); no code copied |
| aurora-silicon/Glass | drivers/AppleDcp, AppleDisplay, AppleAgxGpu, AppleAgxWddm | ba7ea4b (unified-windows) | MIT | read for the brightness and WDDM sections; no code copied |
| Asahi m1n1 (ours) | src/utils.c get_notchless_fb(), src/dart.c | m1n1_windows 0d46666 | MIT | notch formula and T8110 PTE layout, re-written in display_facts.c |
| Aurora Linux J613 DT | panel node | as cited by the brief | GPL (DT) | facts: 2560x1664, 64 notch rows, max brightness 525 |

`m1n1_windows/src/display_facts.c` names aura 416c096b at the UUID table and
`hv_display.c` names aura's kboot_gpu_t8122.c (MIT) at the GPU property list.

## What aura does on J613 (facts, from kboot_display_handoff.c)

1. **No modeset.** It keeps iBoot's running DCP ("Display is already initialized")
   and hands the panel to the Aurora Linux kernel, which runs the full IOMFB protocol
   and starts the PMP. aura itself does no PMP handoff: kboot_pmp_t8122.c only exports
   ADT facts.
2. **DCP __OS_LOG reservation on every T8122 boot.** The DCP keeps writing its
   `__OS_LOG` segment (segment flags 0xa, remap == phys) into RAM that is handed to the
   OS. aura reports seeing it "inside the RAM handed to Linux on every boot checked", near
   the stage-1 load base + 0x120000, and reserves it.
3. **Armed handoff** (`chosen.aurora,t8122-dcp=1` only):
   - display power checked through the ADT clock-gates in PMGR;
   - ASC `CPU_CONTROL` (0x44, bit 4 = run) and `STATUS` (0x48) read;
   - `dart-disp0` must already be locked (T8110 `PROTECT` 0x200 bit 0, iBoot locks it);
   - `dart-dcp` SID 5 and `dart-disp0` SID 0/4 two-level 16K tables walked read-only
     against the iop-dcp-nub `segment-ranges` (24-byte entries phys/iova/remap/size/flags)
     and `segment-names` (';'-separated);
   - only after every check passes does it lock `dart-dcp` itself;
   - publishes reserved-memory, `iommu-addresses`, `apple,firmware-uuid/-version/-compat`
     and a marker; the DT nodes stay disabled until the kernel takes them.
4. **Pinned DCP images** (iop-dcp-nub `uuid`):
   - 90F849E1-B422-367E-B389-50246F8DEC47: macOS 14.7 / 14.8.3 (14.x interface). 14.8.3
     reports the same iBoot string as 14.7 (iBoot-10151.140.19.700.2). The Asahi installer's
     J613 stub is 14.8.3.
   - C042E95C-B9D8-3F0E-94B3-582A08AA6FDD: 26.6.2 (25G83 profile, marker
     `apple,j613-25g83-mapping-handoff`).
   - 93FA4B31-BB97-3B2A-8673-49EA489EE9C1: 27.2.
5. **PMP.** Per Aurora Linux, the 14.x DCP firmware needs the PMP running once a kernel
   drives it with full IOMFB. iBoot drives the DCP with the PMP halted, so m1n1's iBoot
   EPIC path (endpoint 0x23) probably does not need it. *Unverified hypothesis.*

## Our path compared

| | aura + Aurora Linux | ours (m1n1 + Mu + Windows) |
|---|---|---|
| Panel at boot | iBoot DCP kept | iBoot DCP kept, boot framebuffer scanning out |
| Windows image | kernel IOMFB swaps | virtual fb; `j613 screen on` copies it into the boot fb (no DCP calls) |
| __OS_LOG | reserved | **not reserved**: may be in guest RAM or in m1n1's heap (the new report tells) |
| dart-dcp | walked, locked only after checks | m1n1 `dcp_create_firmware_mappings()` maps any segment that dart-dcp does not translate and then calls `pmgr_reset`, which resets the running DCP (risk for physical run D) |
| Firmware | 14.x, 26.6.2, 27.2 pinned | iBoot EPIC only works with the 14.x interface; after 82be99f m1n1 refuses DCP reconfiguration with OS firmware >= 15.0 |
| PMP | Linux starts it | never touched |

The physical DCP handoff rejection (EXP-20261105-006) fits this table: it either ran on a
non-14.x image or hit the segment-mapping reset. The report below says which.

Placement in RAM: chainload.c loads the new m1n1 at the stub's `_base`; m1n1.macho is
0x118000 bytes, so an __OS_LOG at base + ~0x120000 would sit in m1n1's heap rather than in
guest RAM. *Unverified.*

## Pre-existing finding: the 14.x fixes were never merged

`docs/J613-GLASS-2026-12-07.md` lists m1n1 5e99ed9 / 6208e8f as "Already used". They were
dangling commits: no branch contains them and m1n1 HEAD 0d46666 did not have them. They are
now cherry-picked (077d781, 82be99f).

## What was ported (m1n1_windows, branch glass3/display)

| Commit | What |
|---|---|
| 077d781590df (from 5e99ed9) | firmware table 14.2..27.2, `firmware_os_in_range()`, host test |
| 82be99f52cd4 (from 6208e8f) | no DCP iBoot reconfiguration with OS firmware >= 15.0; SWAP_SET_LAYER layout picked by iBoot version (14.x gets the 13.3 layout) |
| 60f812b84b65 | `P_HV_DISPLAY` 0xc28: ADT report (op 1), guarded read-only probe (op 2), placement (op 3); `display_facts.c` (pure, host-tested: UUID table, segment names, __OS_LOG search, RAM region classification, notch height, T8110 two-level walk); read-only `pmgr_adt_power_is_on()` |
| 4fd311cef89a | `hv_fb_mirror_configure_at()`: mirror from a panel row; rows above it cleared once |

Root (same branch): `tools/j613/display.py`, `run_uefi.py` (two small additions),
`scripts/j613` `display)` case, `tests/test_j613_display.py`.

## Switches and log lines

| Switch | Default | Effect |
|---|---|---|
| (none) | always | op 1, ADT reads only. No MMIO, no state change |
| `j613 display probe on` (`firmware/display-probe`, `J613_DISPLAY_PROBE=1`) | off | op 2: reads DCP CPU_CONTROL/STATUS, DART PROTECT and stream TCR/TTBR, walks dart-dcp. Only when the ADT matches (`dart,t8110`) and the display power domain is on; every read is exception-guarded; it never writes |
| `j613 display notch on` (`firmware/display-notch`, `J613_DISPLAY_NOTCH=1`) | off | Windows gets 2560x1600 (run_uefi `--fb-height` default), m1n1 mirrors it from panel row 64. Visible only with `j613 screen on`; an explicit `--fb-height` wins |
| `j613 display log` | | greps `display:`, `gpu:` and `fb mirror` lines out of hv.log |
| `j613 display` | | shows both switches |

The switches are not added to `j613 status`: that block belongs to the coordinator.
Proposed line: `display notch/probe: on|off`.

Main log lines (hv.log):

- `display: OS firmware ... system firmware ...` and `display: DRAM ... m1n1 from ... guest RAM ...`
- `display: DCP image <uuid>, pre-loaded N running N: <14.7/14.8.3 | 26.6.2 (25G83) | 27.2 | unknown>`
- `display: DCP seg i <name> phys .. iova .. remap .. size .. flags ..: <region>`
- one of these three:
  - `display: WARNING: the running DCP writes its __OS_LOG (...) inside the RAM Windows may allocate`
  - `... inside m1n1's own image/heap`
  - `display: DCP __OS_LOG is outside m1n1 and the guest's RAM: OK`
- `display: boot framebuffer ...`, `display: notch yes; notch-safe guest 2560x1600, 64 rows under the notch`
- `display: /backlight user-accessible-max-nits N`
- `gpu: sgx compatible ...`, `gpu: sgx <prop> ...`, `gpu: gfx-asc firmware pre-loaded N, K segments (...)`
- `display: report flags 0x..` (bit names: `tools/j613/display.py` FLAGS; run_uefi prints them in words)
- probe:
  - `display: probe: DCP ... CPU_CONTROL ... (running) STATUS ...`
  - `display: dart-dcp/dart-disp0 ... PROTECT ... (locked|unlocked)` and per-SID TCR/TTBR
  - per segment: `seg i DVA .. -> ..` or `seg i DVA .. NOT mapped in dart-dcp ...`
  - `display: probe flags 0x..`
- notch: `display: mirror placement bottom (notch-safe)`; `HV: fb mirror on: ... , from panel row 64`

## Ruled out

- **Brightness for the mirrored screen.** The iBoot EPIC interface (endpoint 0x23,
  ops 1-6, 15, 16, 18) has no brightness op. Glass AppleDisplay sets brightness through
  every full-IOMFB A408 `swap_submit` (a DAC value), which needs the full IOMFB
  protocol we do not run. No SMC brightness key is known for J613. Nothing portable now.
  The ADT `user-accessible-max-nits` is logged for later.
- **Notch-safe geometry in the standalone image.** Its framebuffer layout is compiled
  in and covered by a golden contract test, so it would need a separate change.
- **Any DCP write, aura-style dart-dcp lock or PMP start.** These change hardware state.
  They need the report first.

## GPU feasibility (WDDM)

aura's T8122 GPU work is ADT metadata export only: G15G, sgx ID register 0xd04000, gen 7
variant 2, core mask 0x3ff. The 14.8.3 firmware is "g15g build c0". Glass AppleAgxGpu /
AppleAgxWddm are WDDM drivers proven only on other Macs (J414s etc.). A Windows WDDM path
on J613 would need all of the following:

- the AGX MMIO, IRQs and the gfx-asc passed through to the guest (no emulation);
- UAT page tables owned by the Windows driver;
- the G15G firmware loaded and initialised with T8122 init data;
- the GPU power and PMP sequencing;
- a native DCP display driver for scanout. With the virtual fb, a GPU without DCP
  ownership gives no visible output.

That is a multi-week project with no part small enough to land now. The only safe step
taken is the `gpu:` lines of the report, so the hardware facts (firmware version, core
mask) land in hv.log for the next study.

## Ideas for other agents (not done here)

- **mu**: reserve the DCP __OS_LOG range in the UEFI memory map, for example from an ADT
  `/chosen` property that m1n1 / run_uefi sets from op 1's result, if the report shows the
  segment in guest RAM.
- **m1n1**: if the report shows it in m1n1's heap, move the heap or chainload base
  around it.

## Hardware check (EXP-20261208-066)

1. A normal run (no switches), then `j613 display log`.
   - Pass: an image line and an __OS_LOG verdict.
   - Record: the UUID, the region of each segment, the report flags.
2. `j613 display probe on`, run, `j613 display log`, then `j613 display probe off`.
   - Pass: the probe flags show power on, DCP CPU running and dart-disp0 locked, with
     no "FAULTED" and no "NOT mapped".
   - Fail: a fault line. The probe stops by itself; keep it off.
3. `j613 screen on` + `j613 display notch on`.
   - Pass: Windows at 2560x1600 below a black strip, and hv.log says `from panel row 64`.
   - Fail: an image cut off or shifted. Turn notch off.
4. A physical-DCP run (run D) only when step 1 shows the 14.x image (`IMAGE_EPIC` set)
   and step 2 shows every segment mapped.

## Unverified

- The __OS_LOG location on this Air, and whether it lands in m1n1's heap.
- That the iBoot EPIC path needs no PMP.
- Which image this Air's Windows stub loads (expected: 14.x, from the Asahi 14.8.3 stub).
- That the guarded probe reads are harmless while the DCP runs. aura reads the same
  registers; m1n1 has not.
- That Mu's GOP and Windows accept 2560x1600 on J613. J313 used 1600 before; J613 has not.
