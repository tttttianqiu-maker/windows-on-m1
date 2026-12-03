# core-soc: AIC, PMGR, CPU cores, cpufreq, MCC, DART, WDT, PSCI/SMP on T8122 (J613)

Agent: core-soc, 2026-12-03. Branch `feat/core-soc` in worktree
`(agent worktree)`, based on `claude/project-thread-3mo34x` (98842aa).

## Sources

| Source | Date / rev | License | Used for |
|---|---|---|---|
| AsahiLinux/m1n1 main, https://github.com/AsahiLinux/m1n1 (clone in (local clone)) | HEAD 5d915bad, 2026-11-25 | MIT up to ce2b8a43^; **GPL-2.0 from ce2b8a43 (2026-09-30, committed 2026-10-02)** | commit log since fork, code ported (MIT-era commits only) |
| MIT snapshot of upstream = ce2b8a43^ (worktree (local clone)) | 2026-09-30 | MIT | diff base |
| tttttianqiu-maker/m1n1_windows full history (bare clone (local clone)) | | MIT | fork point |
| AsahiLinux/linux `arch/arm64/boot/dts/apple/t8122.dtsi`, branch asahi | fetched 2026-12-03 | GPL-2.0+ OR MIT | cpufreq bases, OPP tables, AIC/WDT/DART/PMGR nodes (cross-check) |
| torvalds/linux `drivers/pmdomain/apple/pmgr-pwrstate.c` | master, fetched 2026-12-03 | GPL-2.0 (facts only, nothing copied) | PMGR PS bit semantics |

Fork point: the fork's merge-base with upstream is **faa73cd8** (2025-08-26,
"m1n1: hv: Delete hpm%d for active USB iodevs on Mac Pro"); upstream has 418
commits since. The local m1n1_windows clone is shallow (2026-08-08), so the
full fork history was cloned separately.

## License note (important for future ports)

Upstream m1n1 relicensed to GPL-2.0 in ce2b8a43 (2026-09-30). Every commit
ported here is an ancestor of ce2b8a43^ and therefore MIT. Commits after that
are GPL-2.0 (coordinator: allowed in m1n1_windows if stated, never in Mu).
Flag: fork commit f95d97d says its T8122 chicken bits come from "upstream 70757dc
(GPL-2.0-or-later)" but the files carry `SPDX-License-Identifier: MIT`. The
same `init_t8122_everest`/`init_t8122_sawtooth` bodies exist in the MIT
snapshot (src/chickens/everest.c, sawtooth.c at ce2b8a43^), but the fork's
`init_t8122_common_everest` differs from the MIT-era common block, so its
provenance should be re-checked. The functions are currently unused (NULL in
midr_parts after 0d1325b).

## Findings

| Fact | Source | What the port did | Verdict |
|---|---|---|---|
| CYC_OVRD_DISABLE_WFI_RET (bit 0) survives a core stop/start; with it set WFI loses the register file and can return at RVBAR; upstream clears it in init_cpu | m1n1 c22ca847 (MIT) | init_cpu/hv_configure_guest_wfi set WFI mode 2 only; cpu_sleep() (PSCI CPU_OFF, smp_stop_secondaries) sets the bit | **fixed** 058f09e |
| pmgr_set_mode clears AUTO_ENABLE (28), WAS_CLKGATED (9), WAS_PWRGATED (8) | m1n1 207c3b66 (MIT); Linux pmgr-pwrstate.c apple_pmgr_ps_set() clears the same in the transition write | only PS_TARGET changed | **fixed** 2583f3e |
| wdt-version 2/3: second watchdog at ADT reg[2], write 0 | m1n1 0e88df7b, ffe667db (MIT) | primary only | **fixed** d9fd946 (ADT-gated; J613 ADT value unknown, now logged) |
| T8122 cpufreq: ECPU0 0x210e00000 (1/5), PCPU0 0x211e00000 (1/6), DESIRED1, 0x440f8=1 without APSC snooze, features ppt/llc/amx/pll-relock | m1n1 59dd4575 (MIT); t8122.dtsi cpufreq@210e20000/211e20000, OPP E 1..7, P 1..20 | no T8122 table, runs at boot clocks (`--allow-unsupported-cpufreq`) | **added** 364e33d (new hardware variable) |
| mmu_secondary_setup: dsb sy + invalidate own stack before SCTLR.{C,M} (m1n1 #463/#480) | m1n1 954f80c6 (MIT) | missing | **fixed** 0e4dc42 (+ guard: only while MMU/D-cache off) |
| hv_start_secondary sets BIT(cpu) in hv_cpus_in_guest | m1n1 6a877942 | already BIT(cpu) | ok |
| AGTCNTRDIR copy + CNTHCTL after it | m1n1 d16d7353, a35e52db | present (f95d97d), inactive since features_t8122 has no counter_redirect | ok / see candidates |
| T8122 MCC TZ regs (0x6cc/0x6d0/0x6d8 stride 0x14), 16 ways, T6031 plane/DCS layout | m1n1 fddbddf8 | 90dbf4c identical in effect | ok |
| T6000_DCS_STRIDE 0x200000 | m1n1 029c65e8 (MIT) | fork 0x100000 | not T8122 (M1/M2 Pro/Max only); not changed, note for J313-irrelevant SoCs |
| CPU start offset T8122 = 0x34000 (T8112 value), proxy cpustart same | upstream smp.c, hv/__init__.py | same | ok |
| AIC3: compatible apple,t8122-aic3, reg 0x2d1000000 + event 0x2d1040000; m1n1 reads cap0/maxnumirq/extint base from ADT | t8122.dtsi; upstream aic.c | aic.c identical to MIT upstream except fork additions (aic_set_mask, aic_get_state, aic_set_affinity) | ok; aic_get_state's HW_STATE offset matches Linux/m1n1 layout (IRQ_CFG, SW_SET, SW_CLR, MASK_SET, MASK_CLR, HW_STATE) |
| DART t8122 = "apple,t8122-dart","apple,t8110-dart" | t8122.dtsi | dart.c identical to upstream (no upstream DART change since the fork) | ok |
| WDT node apple,t8122-wdt @ 0x2e42b0000 (Linux uses one reg) | t8122.dtsi | ADT-driven | ok |
| rvbar only when apple_sysregs_unlocked | m1n1 73395468 | unconditional | no effect on M3 (unlocked in upstream features_m3); not ported |
| TLBI *E1OS passthrough, MDSCR shadow | m1n1 ea64daaa, 741c4926 | not needed: fork's hv_init HCR has no TTLBOS/TDA | not ported |
| M-core is_ecore fix, M4+ RVBAR/WFI items | 5d84c4c3, 3a69c73f | M3 has no M-cores, is "unlocked" | n/a |

## Code changes (branch feat/core-soc)

| Commit | Change | Test |
|---|---|---|
| 058f09ea5b7713f12d3d57774eec3f8c04f497b1 | chickens, hv: clear CYC_OVRD_DISABLE_WFI_RET with WFI mode 2 (c22ca847) | tests/cyc_ovrd_policy_test.c |
| 2583f3e63cfa07e76360f512d94d9d09fa03d945 | pmgr: clear AUTO_ENABLE / WAS_* on state change (207c3b66) | tests/pmgr_ps_policy_test.c |
| d9fd946bc1cf34de2a68c78ffefbfe9e3e38b738 | wdt: disarm reg[2] watchdog for wdt-version 2/3 (0e88df7b, ffe667db) | tests/wdt_policy_test.c |
| 364e33d76f0a3a20c27b4b07ce462511f461b0bc | cpufreq: T8122 support (59dd4575) | tests/cpufreq_state_test.c extended |
| 0e4dc42bc126bb604ef8318c0215f84f16eeec04 | memory: dsb + stack invalidate in mmu_secondary_setup (954f80c6) | tests/mmu_secondary_policy_test.c |
| 80722d73f7b26adf52b2385d05ad3c55f9a993d3 | include order (clang-format), no behaviour change | - |

Verification: `make host-tests` 62/62 ok (baseline 58 + 4 new). Full
cross-build works here: `make USE_CLANG=1 ARCH=aarch64-linux-gnu- TOOLCHAIN=`
(clang 18 + ld.lld, rust target aarch64-unknown-none-softfloat added) links
build/m1n1.bin with no new warnings. clang-format clean on all touched lines
(pre-existing warnings in cpufreq.c/hv.c untouched).

## Candidates needing hardware runs (not changed)

1. **cpufreq on J613 (364e33d)** is on by default once merged: run_uefi.py's
   cpufreq_init() will now succeed and raise E to P-state 5, P to 6. Treat it
   as its own hardware variable (expect `cpufreq: Initializing clusters`, no
   "Timed out", then faster boot). If it must stay out of a build, leave
   this commit unmerged.
2. **PMGR AUTO_ENABLE (2583f3e)** changes every m1n1 power-on (MTP, USB, Wi-Fi
   PCIe domains). Low risk (upstream m1n1 and macOS do it), but it touches
   paths validated in EXP-028+; run it in a build that changes nothing else.
3. **WDT (d9fd946)**: the J613 ADT wdt-version is unknown. The next log line
   `WDT: ...` / `Secondary WDT register @` records it.
4. **T8122 chicken bits / features_m3**: still off after EXP-20261107-024 (bundle
   reset the Air in DXE). Bisect order if ever retried: counter_redirect
   alone, then init_t8122_* (compare the fork's init_t8122_common_everest to
   upstream MIT src/chickens/everest.c init_common_everest first), then
   uncore/nex/siq/amx flags. Not changed here.
5. **AGTCNTRDIR**: with counter_redirect off, secondaries started from reset
   keep the register's reset value; boot CPU read 0 in EXP-024. Upstream
   writes 0 on every M3 core. Harmless to test, but needs a run.
6. **Device-nGnRnE SMP shared section** (upstream d16a2f4e, MIT, 2026-09-27):
   spin_table/target_cpu/_reset_stack are read by secondaries with MMU off
   while the boot CPU writes them cached; the fork only cleans _reset_stack.
   Porting needs linker-script + memory map changes that interact with the
   hv stage-2 setup, so left as a candidate if SMP start-up flakes appear.
7. upstream ae266e1d (T6031/T6034 cpufreq fix) and 029c65e8 (T6000 DCS stride)
   are not ported; neither touches T8122 or J313 (T8103).
