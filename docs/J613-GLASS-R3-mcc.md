# J613 Glass round 3: T8122 MCC, carveouts, CPU features (agent mcc, 2026-12-08)

Scope: our m1n1's T8122 low-level paths (MCC/TZ carveouts, SMP, chicken bits, M3
CPU features, MTP DMA window, start-up layout) against aurora-silicon/aura, which runs
on T8122 (J613/J615). Goal: anything that explains the open SError
(CLAUDE.md "SErrors": L2C_ERR_ADR 0x103fbbdc140 / 0x103fc1f4600, builds 35/36).
Rounds 1/2 (docs/J613-GLASS-2026-12-07.md) are not redone.

## Sources inspected

| Repo @ revision | Path | Licence (file SPDX) | Use |
|---|---|---|---|
| aura main @ 416c096b (the brief said 877f317a; 416c096b is the clone's main) | src/mcc.c | MIT AND GPL-2.0-only | facts only |
| aura main | src/smp.c, src/chickens.c, src/startup.c, src/start.S, src/kboot.c, src/chainload.c | MIT AND GPL-2.0-only | facts only |
| aura main | src/chickens/everest.c, sawtooth.c | MIT | values already in our chickens_everest.c / chickens_sawtooth.c (f95d97d); nothing new copied |
| aura main | tests/python/test_mcc_adt_counts.py, test_mcc_firmware_cache.py, test_smp_locked_boot_rvbar.py, test_smp_guest_rvbar.py | MIT | facts |
| aura main | tests/python/test_m3_mtp_dma_window.py | MIT AND GPL-2.0-only | facts only |
| aura main | tests/python/test_pmgr_topology.py | GPL-2.0-only | facts only |
| aura diag/j613-sleep-commit-state @ 3af342ab | src/sptm_virt_s2.c, tests/python/test_sptm_t8122_amcc.py | file headers MIT AND GPL-2.0-only / MIT | lock-regs facts only |
| aura fix/j613-pcie-hyphen-alias @ e6388438 | kboot USB4 alias | - | not relevant (Linux DT alias) |
| aura commits 95e31266 (mcc counts), dda282e6 / 8bd67a82 (live logs) | commit messages + diffs | - | facts |

No code was copied. Every port below is a reimplementation from facts.

## What applies to J613

- **TZ carveouts** (applies). aura unmaps the TZ windows read from the MCC, falls back to
  iBoot's ADT list (`/chosen/carveout-memory-map` region-id-4, region-id-2) when the MCC
  driver is not up, and checks that the MCC windows agree with that list. We only had the
  MCC path: if `mcc_init` failed, or the register layout were wrong, nothing was unmapped
  and nothing said so.
- **ADT count width** (applies). `!ADT_GETPROP(...)` never fires: ADT_GETPROP returns the
  length or a negative error. A missing or 8-byte `plane-count-per-amcc` /
  `dcs-count-per-amcc` silently gave 0 planes (aura 95e31266 reads 4 or 8 bytes).
- **AMCC read-only region** (applies, diagnostic). J613 ADT (macOS 25G83) has
  `/chosen/lock-regs/amcc`: aperture-phys-addr 0x220000000/0x222000000 (= our AMCC plane
  bases), aperture-size 0x200000, plane-count 2, plane-stride 0x40000; registers
  lower 0x690, upper 0x694, enable 0x698, lock 0x69c, write-disable 0x6a0;
  cache-status 0x1c00, page-size-shift 14. Whether iBoot leaves it enabled at m1n1 time is
  **unverified**.
- **Live coprocessor logs** (applies, diagnostic). aura dda282e6: on a J613 with the v1.6.1
  stage 1, iBoot leaves the DCP and DCPEXT `__OS_LOG` buffers running at stage-1 base +
  0x120000 and + 0x140000, 0x20000 each (segment-ranges entries with flag 0xa). Our m1n1's
  .bss is at +0x114000..+0x184000: `pcpu` (hv per-CPU, +0x122600), the emulated NVMe
  `queue_ctrl` (+0x12e000), `ring` (+0x14f050) and the hv_autonomous runtimes (+0x15a110,
  +0x15f330) all lie inside those windows **if** our stage 1 leaves them at the same offsets
  (**unverified** on our Air; the new report line answers it). This is memory corruption,
  not the L2C SError signature, but it can explain other unexplained hangs.
- **M3 features** (applies, opt-in). aura `features_m3`: disable_dc_mva, acc_cfg,
  apple_sysregs_unlocked, sleep GLOBAL, uncore V2, nex_powergating, fast_ipi, mmu_sprr,
  siq_cfg (route 2), amx, actlr_el2, counter_redirect (AGTCNTRDIR_EL1/EL12 = 0); its
  init_cpu also clears CYC_OVRD_DISABLE_WFI_RET. Ours (features_t8122) has fast_ipi + cyc_ovrd
  only; the bundle reset the Air in EXP-20261107-024 and was never bisected. Notable: we do
  not set HID4/EHID4 DISABLE_DC_SW_L2_OPS and do not trap set/way (no HCR_TSW), so guest
  `DC CISW/CSW` reach the shared L2 by set/way. Upstream m1n1 sets it on every M1-M3.
  `apple_sysregs_unlocked` only gates which IMPDEF registers aura reads/copies (exception
  dump, hv.c, chainload RVBAR staging); no hardware change, not made a switch.
- **MTP DMA window** (applies, diagnostic). Our IOVA window is
  ALIGN_UP(vm-base + 0x10000000, 32M) .. +256 MiB; we never compared it with the DART's
  `vm-size`. Now logged.
- **SMP / RVBAR**: ruled out. aura: RVBAR unlocked A7..M3, a store to a locked RVBAR
  SErrors on T8122. Our smp.c skips a locked boot CPU and writes only secondaries; same
  as aura.
- **pmgr topology**: aura's test notes ISP_CPU_CORE0/1 name a missing parent (176) on J613.
  Only matters if pmgr_init walks parents strictly; not changed here.
- **diag/j613-sleep-commit-state**: SPTM virtualisation; only the lock-regs facts used.
- **fix/j613-pcie-hyphen-alias**: Linux DT alias only; not relevant.
- **Mu**: PcdSystemMemoryBase/Size come from boot args (EarlySetup), so carveouts above
  mem_size should already be outside the UEFI memory map; not changed (no Mu build).

## Ported (m1n1_windows glass3/mcc 108b7a97)

1. `mcc_unmap_carveouts`: reads iBoot's ADT TZ list (validated: 16 bytes, page aligned,
   inside DRAM, not in OS RAM); if the MCC is not driven, or the MCC TZ windows lie outside
   DRAM or do not cover that list, the ADT list is unmapped instead (m1n1 and, via
   P_MCC_GET_CARVEOUTS, the guest stage 2). Pure bug fix: on a healthy J613 the windows
   cover the list and behaviour is unchanged except for one more log line.
2. `mcc_init_t6031`: 4- or 8-byte counts; a bad count logs and turns cache control off.
3. `mcc_report()` (hv_init, T8122 only, read-only): AMCC RO-region registers, live
   coprocessor logs, m1n1 layout.
4. SError dump: names the ADT carveout-memory-map / memory-map entry holding L2C_ERR_ADR.
5. hv_mtp: IOVA window checked against the ADT vm-size (log only).
6. Opt-in M3 tuning, proxy `P_HV_M3_TUNE` = 0xc2c, default off.
7. Pure helpers `src/mcc_check.c` + host test `tests/mcc_check_test.c`.

Root: `tools/j613/m3tune.py`, `run_uefi.py` (sends the mask before `hv.init()`),
`scripts/j613` (`m3` case), `tests/test_j613_m3tune.py`.

## Switch: `j613 m3 <name>|off|list`

One name at a time (firmware/m3-tune, or `J613_M3_TUNE`). Applied on the boot CPU when the
op arrives and on every secondary in init_cpu when hv_init starts them.

| name | bit | effect |
|---|---|---|
| p-chickens | 0 | init_t8122_everest on P cores |
| e-chickens | 1 | init_t8122_sawtooth on E cores |
| dc-mva | 2 | HID4/EHID4 DISABLE_DC_MVA + DISABLE_DC_SW_L2_OPS |
| siq | 3 | SIQ_CFG_EL1 = 2 |
| cntrdir | 4 | AGTCNTRDIR_EL1/EL12 = 0, copied to guest CPUs |
| wfi-ret | 5 | clear CYC_OVRD_DISABLE_WFI_RET |
| nex-pg | 6 | HID13 reset cycles 12, HID14 NEX power gating (P) |
| acc-bp | 7 | ACC_CFG BP_SLEEP(3) |

Log lines: host `M3 tuning: dc-mva ON (hv.log 'M3 tune:')`; hv.log
`M3 tune: mask 0x4 requested (opt-in, default 0)` and one
`  M3 tune: cpu P|E applied 0x4 ( dc-mva )` per CPU. A standalone config key was not added
(assisted runs first).

## New hv.log lines (all builds with this m1n1)

```
MCC: Initialized T8122 MCCs (N instances, P planes, C channels)
MCC: TZ windows cover iBoot's ADT TZ carveouts (2 of 2 listed)
MMU: Unmapping TZn region at 0x...                  (or)
MMU: MCC TZ windows do not cover the ADT list: unmapping iBoot's TZ carveout list instead
MCC: AMCCm plane p RO region lower .. upper .. enable .. lock .. wdis ..
MCC: m1n1 image 0x..0x.. (bss +0x..+0x..), heap top 0x.., OS RAM end 0x..
MCC: live log dcp/... 0x...+0x20000: OVERLAPS m1n1 bss (m1n1 base + 0x120000)
MCC: N live coprocessor log segment(s) (flag 0xa) in the ADT
hv_mtp: ADT vm-size 0x..: iova window inside|OUTSIDE [vm-base, vm-base+vm-size)
  0x103fbbdc140 is inside /chosen/carveout-memory-map region-id-N (0x..+0x..)   (SError dump)
```

## SError hypotheses, ranked, one hardware check each

Run every check with a normal run (`j613 go`), then
`grep -E "MCC:|MMU: Unmapping|M3 tune|hv_mtp: ADT vm-size|SError|L2C_ERR|is inside" hv.log`.

1. **TZ carveouts still mapped / wrong TZ register layout.** Check: "MCC: Initialized
   T8122" and "TZ windows cover iBoot's ADT TZ carveouts (2 of 2)" present, the
   "Unmapping TZn" ranges contain 0x103fbbdc140 and 0x103fc1f4600. Fail: "do not cover"
   or "stay mapped" (then the ADT list is what got unmapped: report it).
2. **Guest set/way L2 maintenance** (DISABLE_DC_SW_L2_OPS not set). Check: one run with
   `j613 m3 dc-mva`. Pass: no SError where the baseline had one, Windows boots. Fail:
   SError or reset (`j613 m3 off`).
3. **A non-TZ carveout reached** (above mem_size). Check: the next SError dump's
   "is inside ..." line names the entry; if it is not region-id-2/4, that region must be
   unmapped too (stage 2 and m1n1).
4. **AMCC RO region left enabled by iBoot.** Check: "RO region ... enable" value. Pass:
   enable 0. If non-zero, compare lower/upper (16 KiB pages) with the SError address.
5. **Missing chicken bits.** Check: `j613 m3 p-chickens`, later `e-chickens`, one per run.
   Pass: boots as baseline. Fail: reset in DXE like EXP-024 (that piece is the culprit).
6. **Live DCP/DCPEXT logs inside m1n1** (corruption, not this signature). Check: "live log
   ... OVERLAPS m1n1 bss". Pass: "outside m1n1 and OS RAM". If it overlaps: next round
   moves m1n1 above the logs (aura chainload stages the image above them) or pads .bss;
   Mu should mark any log inside OS RAM as reserved.
7. **MTP IOVA window outside the DART's range.** Check: "iova window inside". Fail:
   "OUTSIDE" means MTP DMA can fault; shrink the window to vm-size.

Context: no SError has been logged since the TZ fix (build 38/39 on), but the "Unmapping TZn"
lines were never captured either, so 1 is still unconfirmed.

## Not done / unverified

- The live-log offsets on our Air's stage 1, the RO-region state and the lock-regs
  property names on our firmware are unverified until the first run with this build.
- No relocation of m1n1 or Mu reservation for live logs (needs the report first).
- No standalone config key for `m3`.
- Pre-existing root test failure, not from this work:
  `tests/test_j613_standalone_config.py::test_example_names_every_switch_the_parser_knows`
  (m1n1 0d46666 added the `usb_tunables` key; the root example file does not name it).
