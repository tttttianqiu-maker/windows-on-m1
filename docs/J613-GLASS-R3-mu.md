# Glass round 3, Mu: Aurora's T8122 / J613 Project Mu vs ours (2026-12-08)

What Aurora Silicon's Project Mu fork has for the M3 MacBook Air (J613) and its SoC
(T8122), what of it fits this port, and what was changed. Our J613 Mu boots Windows on the
Air; Aurora's J613 package says itself that no T8122 machine was ever booted with it. Where
the two disagree, ours wins unless Aurora's data is a plain fact (device tree) that ours
gets wrong.

## Sources inspected

| Repo, path | Revision | Licence (file SPDX) | Use |
|---|---|---|---|
| aurora-silicon/mu `Silicon/Apple/T8122FamilyPkg/` (PPTT, MADT, GTDT, Cpus.asl, CSRT, T8122Topology.h, dsc.inc, Readme) | 063c6b3 (main, 2026-08-24; the brief names d58fe9f, the clone is at 063c6b3) | BSD-2-Clause-Patent OR MIT | compared, nothing copied |
| aurora-silicon/mu `Platform/MacBookAir13M3Pkg/`, `MacBookAir15M3Pkg/` | 063c6b3 | BSD-2-Clause-Patent | SMBIOS strings compared |
| aurora-silicon/mu `Silicon/Apple/AppleSiliconPkg/Drivers/SmbiosInfoDxe/` | 063c6b3 | BSD (EDK2 / SurfaceDuoPkg lineage) | compared; ours reimplemented smaller, no code copied |
| aurora-silicon/mu `Silicon/Apple/AppleSiliconPkg/DeviceTree/t8122.dtsi`, `t8122-j613.dts`, `t8122-jxxx.dtsi`, `t8122-pmgr.dtsi` | 063c6b3 (vendored Asahi Linux trees) | GPL-2.0+ OR MIT | **facts only**: cache sizes, OPP table, model string |
| aurora-silicon/mu `Docs/PLATFORMS.md`, `Docs/FORK.md` | 063c6b3 | docs | context: T8122 is "Readme only / UNVERIFIED" there |
| our m1n1 `src/hv_psci.c`, `src/hv_exc.c` | glass3/mu (0d46666) | MIT | checked for _LPI and PMU questions |

## What Aurora has for T8122/J613, and the verdict

| Item | Aurora (UNVERIFIED) | Ours | Verdict |
|---|---|---|---|
| PPTT topology | 1 package, 2 clusters (E UIDs 0-3, P 4-7), **no cache nodes**; L2 sizes only as `#define`s in T8122Topology.h; cluster IDs 0/1 | same shape; cluster IDs 1/2 = DSDT CLU0/CLU1 `_UID` (round-3 fix 5d3dcfd); heterogeneous package flag | Ours is more correct. **Ported: cache nodes** (below) |
| MADT boot CPU | `T8122_BOOT_CPU_UID 0` (Sawtooth-0 first) | Everest-0 (0x10100) first, EXP-20261107-025 | Ours is right (hardware-proven); Aurora's would make Windows CPU_ON itself |
| MADT GIC ITS | none (their AIC bridge has no ITS) | ITS at 0x5200000000 where m1n1 emulates it | Ours matches our m1n1; keep |
| MADT PMU GSIV | 0 ("no number to copy") | 58/50/54/54/54/62/34/38, inherited from the M1 tables | Not changed. m1n1 delivers PMU overflow to the guest as an FIQ (hv_exc.c `pmc_pending`), never as these SPIs, so the GSIVs are dead but harmless; Windows boots with them. Candidate for a later one-variable run (set 0) |
| Efficiency class | E 0, P 1 | E 0, P 1 | Same |
| GTDT | timer GSIVs 17/18 (+19/20 for secure-EL1 / EL2) | 17/18, 0 for secure-EL1 and EL2 | Same where Windows looks; m1n1 injects only 17/18. `PlatformTimerOffset` checked: 104 = table length (6.3 and 6.5 GTDT are both 104 bytes), correct |
| FADT | HW-reduced, PSCI/SMC; minor version field = major revision (wrong) | ours fixed to minor 4 in round 3 | Ours is right |
| SPCR / DBG2 | none for T8122 | DBG2 on m1n1's PL011 page, no SPCR | Keep; Windows needs no SPCR, and the Samsung UART has no Windows driver |
| `_LPI` / CPU idle | none | `PLPI`/`CLPI` packages exist but `_LPI` is commented out | **Ruled out** (below) |
| Thermal zone | none in Mu; DT has no thermal zones | none | **Ruled out for this round** (below) |
| Battery `_BTP` | none (their battery is a separate miniport, `NTAS0053`) | AVHD battery, GED notifies on every change | **Ruled out** (below) |
| SMBIOS identity | Type 1 strings still "Not Specified" in the driver; PCDs `MacBook Air (13-inch, M3, 2024)` / `J613`; CPU `T8122` / `Apple M3`; chip name from ADT `chip-id` | driver ignored every PCD; J613 PCDs said `MacBook Air (Mid 2020)` / `MacBookAir10,1`; T8122 CPU PCDs said `T8103` / `Apple M1`; Type 4 always 6 cores, 3228 MHz | **Ported (reimplemented)** (below) |
| SoC id | `PcdAppleSocIdentifier 0x8122`, `-DSILICON_PLATFORM=8122` | 0x8103 / 8103 | Corrected; no code path changes (below) |
| CSRT (AIC geometry) | stub, not built | not needed (m1n1 vGIC) | Not applicable |
| ANS/GPU/display/media publication switches | many `NTASI_*` | m1n1 owns these devices | Not applicable (different contract, see round 1) |

## What was changed

### PPTT cache nodes (CHG-20261208-70, mu 06c5bc4)

`mu/Silicon/Apple/T8122FamilyPkg/AcpiTables/PPTT.aslc`. Facts from the T8122 device tree
(`t8122.dtsi`, GPL-2.0+ OR MIT, facts only):

| | L1I per core | L1D per core | L2 per cluster |
|---|---|---|---|
| Sawtooth E (cluster 0, UIDs 0-3, efficiency 0) | 128 KiB | 64 KiB | 4 MiB |
| Everest P (cluster 1, UIDs 4-7, efficiency 1) | 192 KiB | 128 KiB | 16 MiB |

- Each core node gets two private resources (its own L1I and L1D, ACPI 6.5 5.2.30.2),
  each cluster node one (its unified L2); the L1s point at their cluster's L2, the L2 is the
  last level described (the SLC is not in the DT). 18 cache type structures, revision-3
  layout with unique non-zero cache IDs. Table grows from 0x100 to 0x340 bytes.
- Only **size, cache type and cache ID** are flagged valid (flags 0x91). Sets,
  associativity, line size, allocation type and write policy are not in the DT and were not
  measured here, so their valid bits stay clear. The fields still hold self-consistent
  placeholders (64-byte L1 / 128-byte L2 lines, 8-way / 16-way, sets = size / (ways x
  line)) so a consumer that ignores the bits never divides by zero. **Unverified**: the
  real associativity and line sizes.
- Processor nodes are unchanged (same UIDs, flags, parents; checked by disassembling the
  old and new built tables with iasl 20230628).
- Why: without cache nodes Windows has no source for which cores share an L2 but its own
  CCSIDR reads; with them `GetLogicalProcessorInformationEx(RelationCache)` / Task Manager
  can report the M3's real per-cluster L2. No CPU, interrupt or memory behaviour changes.

### SMBIOS identity (CHG-20261208-71, mu 3acd58c)

- `SmbiosInfoDxe.c` now reads the identity PCDs that every platform DSC already set but
  the driver never used: Type 1 product name, version, SKU, family; Type 4 processor
  version (chip name), part number (T-number), MaxSpeed (new PCD
  `PcdSmbiosCpuMaxSpeedMhz`, default 3228 = the old hard-coded M1 value, so other
  platforms keep it) and core/thread counts from `PcdCoreCount` (was a fixed 6). An empty
  PCD falls back to "Not Specified" so the string set cannot end early. Reimplemented; the
  shape follows Aurora's driver (which also derives counts from the ADT), no code copied.
- J613 values: product `MacBook Air (13-inch, M3, 2024)` (DT `model`), version
  `Mac15,12` (what m1n1 read on this Air, 2026-11-05 bring-up), SKU `J613`, family
  `MacBook Air`; CPU `Apple M3`, part `T8122`, MaxSpeed 4056 MHz (Everest opp20, the M3's
  top operating point; m1n1 runs the cores lower, this is the hardware maximum).
- Side effect on J313 (M1 Air), which shares the driver: it now reports its own PCDs
  (`MacBook Air (Mid 2020)`, `MacBookAir10,1`, `Apple M1`, 8 cores) instead of "Not
  Specified". Not built or run here.
- Not changed: Type 7 cache records (M1-era sizes, shared template), serial numbers
  (ADT reading is still a TODO in the driver).
- Possible Windows-side effect: the SMBIOS-derived Computer Hardware IDs change, so
  Windows sees a "new" system model string. Nothing in this stack keys on them. If the
  install was activated by hardware ID, activation may want to re-check (unverified; the
  SMBIOS UUID is unchanged).

### SoC identifier (CHG-20261208-71, mu 3acd58c)

`PcdAppleSocIdentifier` 0x8103 -> 0x8122 and `-DSILICON_PLATFORM=8103` -> 8122 in the J613
build. Checked before changing: the only reader of the PCD is `AppleSiliconPciPlatformDxe`,
which special-cases 0x6020-0x6022 only and is not in the J613 FV; no source tests
`SILICON_PLATFORM`. So this is a label fix with no code-path change. `USES_MAC_CPU` (which
only chose the M1-vs-A14 SMBIOS CPU strings) is gone from the J613 DSC.

## Ruled out, with reasons

- **`_LPI` / LPI states.** Windows on ARM idles with WFI without `_LPI`, and m1n1 traps
  guest WFI already. A power-down LPI state would call PSCI CPU_SUSPEND, and m1n1's
  `hv_psci_start_cpu_suspend` does not implement power-down (it runs a WFI at EL2 inside
  the trap and returns, `cpu_sleep(true)` commented out), so Windows would get a
  "successful" power-down that did not lose context and did not resume at its entry point.
  A WFI-only `_LPI` adds nothing. Needs real CPU_SUSPEND in m1n1 first.
- **Thermal zone.** No thermal data in Aurora's Mu or in the DT it vendors. A useful
  `_TZ` needs a temperature in the AVHD page (m1n1 SMC read of `Tp0*`/`Te0*`), which is the
  cpufreq/thermal agent's block (+0x280), not Mu's. Suggested ASL once that exists: one
  `ThermalZone` reading a millikelvin/decikelvin field, `_CRT` 105 C, `_PSV` 95 C
  (Aurora Linux J613 values from round 2), `_TZP` 50 (5 s polling) or a GED notify. Not
  written now: a `_CRT` that reads garbage would shut Windows down.
- **Battery `_BTP`.** m1n1 already raises the battery GED after every refresh that changed
  something, and `_EVT` notifies 0x80, so Windows re-reads `_BST` on every change. A `_BTP`
  could only store the trip point; nothing in m1n1 compares against it, so it would
  promise alarms it cannot deliver. Not useful until m1n1 reads a trip value from the page.
- **MADT PMU GSIVs -> 0.** Probably right (see table) but a change to what Windows' HAL
  registers at boot with no benefit today; leave for a one-variable run.
- **Aurora's MADT/PPTT/Cpus.asl as a whole.** Boot CPU first-entry, ITS and cluster IDs
  are wrong for our m1n1 contract (see table).

## Verification done here

- Docker build of the J613 Mu + m1n1 (`windows-on-m1-build:local`, `build-development.sh
  --display virtual --debug uart`): passes; `dist/j613/debug-uart/` produced.
- Built `PPTT.acpi` disassembled with iasl 20230628: 29 subtables, no warnings; processor
  nodes identical to the previous build's table; cache nodes as listed above.
- Built `SmBiosTableDxe.efi` contains `MacBook Air (13-inch, M3, 2024)`, `Mac15,12`,
  `J613`, `Apple M3`, `T8122`.
- `tests/test_j613_acpi_tables.py`: new `test_binary_pptt_caches_are_the_t8122_hierarchy`
  (compiles the table with the host compiler and walks it: one L1I + one L1D per core with
  the DT sizes for its cluster, L1 -> own cluster's L2, unique non-zero IDs, flags 0x91,
  placeholder consistency), `test_smbios_reads_every_identity_pcd_it_declares`,
  `test_j613_smbios_identity_is_the_m3_air`.

## Hardware check for the owner

No switch: these are table contents. One normal run with a build that has them (no other
change in the same run).

1. Windows boots to the desktop as before. **Fail** = a stop before the desktop with
   `ACPI_BIOS_ERROR` or a hang right after "Booting Windows": go back to the previous
   build's `J613_EFI.fd` (any older `j613-*.tar.gz`) and report it; the PPTT is the suspect.
2. In Windows, PowerShell:
   `Get-CimInstance Win32_ComputerSystem | fl Manufacturer,Model,SystemFamily,SystemSKUNumber`
   **Pass**: `Apple Inc.`, `MacBook Air (13-inch, M3, 2024)`, `MacBook Air`, `J613`.
   `Get-CimInstance Win32_Processor | fl Name,NumberOfCores,MaxClockSpeed,L2CacheSize`
   **Pass**: Name `Apple M3`, 8 cores, 4056.
3. Task Manager > Performance > CPU: L1/L2 cache lines filled in. **Pass**: L2 shows
   20.0 MB (4 + 16) or the per-cluster sizes; nothing else in the CPU view changed.
4. `coreinfo64 -c -l` (Sysinternals, optional): cores 0-3 share a 4 MB L2, 4-7 a 16 MB L2.
