# media-eco: Display/DCP, audio, GPU, ISP on J613 + M3 ecosystem sweep

Agent `media-eco`, 2026-12-03. Branch `feat/media-eco` in worktree
`(agent worktree)`, based on `claude/project-thread-3mo34x` (98842aa).
Builds on docs/J613-RESEARCH-2026-11-09.md §3 and §6. Nothing here was run on hardware.

## 1. Headline

**The J613 "physical DCP rejected" result (EXP-20261105-006, `EPIC: IOP returned 0xe00002c2`)
probably has a software cause in the fork. It is not an M3 firmware limit.**

- The Asahi installer installs a **macOS 14.8.3** stub for `j613ap` / T8122
  (`CHIP_MIN_VER[0x8122] = "14.8.3"`, the `IPSW("14.8.3", ...)` entry lists j613ap).
  14.8.3 reports `iBoot-10151.140.19.700.2`, the same string as 14.7. Upstream m1n1
  notes "Same as 14.7" for 14.8.3, and Linux treats the M3 DCP ABI as `14.7.0`.
- The fork's `fw_versions[]` stopped at 15.0 and did not have that string, so
  `os_firmware.version == V_UNKNOWN == 0`.
- `dcp_ib_swap_set_layer()` picked the struct layout with `os_firmware.version < V13_3`.
  `V_UNKNOWN` therefore got the **macOS 12.3 layout**. That struct is 8 bytes shorter
  than the 13.3+ layout, and the 14.x DCP firmware received it. `0xe00002c2` is
  `kIOReturnBadArgument`, which fits a malformed argument.
- Upstream m1n1 refuses DCP iBoot reconfiguration only for OS firmware **>= 15.0 beta 1**
  (8095415, 5e3a756). So 14.x is the generation that m1n1's iBoot interface is expected to work with.
- Fixed in `6208e8f`, with the version table in `5e99ed9`. It still needs a hardware
  run (see §6 C1).

## 2. Sources (fetched 2026-12-03)

| Source | Rev / date | License | Used for |
|---|---|---|---|
| AsahiLinux/m1n1 https://github.com/AsahiLinux/m1n1 | main 5d915ba (2026-11-26) | MIT up to ce2b8a4 (2026-09-30/10-02 relicense), GPL-2.0 after | 717054a, 3e354a2 (version table, MIT); 8095415 (DCP guard, MIT); 5e3a756, 1795c4a, a5cbbe8, ead1e15 (GPL-2.0, facts only, own code); 529fdad (kboot DCP compat 14.7); 2a6de6a/493aa79 (python DCP IPC V14_7 ABI, MIT, pre-relicense); 4184923 (AGX G15/G15X versions) |
| AsahiLinux/asahi-installer src/main.py https://github.com/AsahiLinux/asahi-installer/blob/main/src/main.py | 0259acb (2026-11-24) | MIT | J613 stub = macOS 14.8.3, min SFR 14.6 |
| AsahiLinux/linux branch `asahi` arch/arm64/boot/dts/apple/t8122.dtsi, t8122-j613.dts | 201be96 (2026-11-16) | GPL-2.0+ OR MIT | DCP/DART/mbox/MCA/ADMAC/I2C/amp/codec/ISP/fpwm facts |
| AsahiLinux/linux drivers/gpu/drm/apple (dcp.c, apple_drv.c, dcp_backlight.c) | 201be96 | GPL-2.0 (dcp_backlight.c: GPL-2.0-only OR MIT) | facts only: fw_compat 12.3/13.5/14.7, t8122 `broken_premult`, brightness table |
| torvalds/linux master (7.4-rc5) | 2026-12 | GPL-2.0+ OR MIT (dts) | t8122.dtsi and t8122-j613.dts are upstream |
| AsahiLinux/speakersafetyd conf/apple/j613.conf https://github.com/AsahiLinux/speakersafetyd | fa6f1ca (2026-06-05, "Add M3 generation devices") | GPL-2.0-only | J613 speaker thermal parameters (facts) |
| AsahiLinux/asahi-audio | f8f2053 (2026-11-19) | MIT/GPL dual (LICENCE.MIT + LICENSE) | J613 uses the j413 FIR graphs (`graph-j613.json`, `mic-j613.json`), ALSA `hw:AppleJ613,1`, mic `hw:AppleJ613HPAI,0` |
| Asahi blog: M3 announcement https://asahilinux.org/2026/09/m2-episode-1/ ; Progress Report 7.3 https://asahilinux.org/2026/11/progress-report-7-3/ ; M3 feature table https://asahilinux.org/docs/platform/feature-support/m3/ | 2026-09-06, 2026-11-07 | CC | status |
| aurora-silicon/m1n1 https://github.com/aurora-silicon/m1n1 (aurora-wip cd714cd, satchlj/j613-stage1 6c546e1, satchlj/j613-native26-external-20261104 a823f72, j873 e8a1720) | 2026-10..11 | MIT | kboot_display_handoff.c J613 profiles, DCP UUIDs, J613 notes, OSLog placement, media handoff design |
| aurora-silicon/mu https://github.com/aurora-silicon/mu (j813-windows, j516c-windows, j804-windows, feat/native-aic-acpi) | to 2026-12-03 | BSD-2-Clause-Patent | Windows ACPI work on other boards |
| aurora-silicon.github.io src/data/support.json | 2026-11 | — | J613 Linux status per Aurora |
| cornch-k/NWOAS https://github.com/cornch-k/NWOAS | a781b73 (2026-11-26) | MS-PL for the audio driver (SimpleAudioSample base); repo otherwise unstated | Windows PortCls speaker driver with a thermal model (J274) |
| paulsmir/windows-on-m1 https://github.com/paulsmir/windows-on-m1 | 6c65673 (2026-11-07) | MIT | Windows WDDM AGX (G13) driver, AppleAns |

## 3. Findings: display / DCP

| Fact | Source | What the port does | Verdict |
|---|---|---|---|
| J613 Asahi stub OS firmware = macOS 14.8.3, iBoot-10151.140.19.700.2 (= 14.7 string) | asahi-installer main.py; m1n1 717054a comment "Same as 14.7"; aurora DCP8_UUID comment "14.7 interface" | fork table ended at 15.0, so V_UNKNOWN | **fixed** 5e99ed9 (14.2..27.2 table) |
| iBoot SWAP_SET_LAYER has two layouts (12.3, 13.3+) chosen by OS fw | fork/upstream dcp_iboot.c | V_UNKNOWN (0) took the 12.3 layout | **fixed** 6208e8f (pick by iBoot version) |
| m1n1 DCP iBoot reconfiguration is unsupported with OS fw >= 15.0b1 ("will fail and likely crash DCP") | m1n1 8095415 (MIT), 5e3a756 | no guard; display_prepare_guest_surface would boot DCP and try | **ported** 6208e8f (configure + guest surface refuse before touching DCP) |
| Sequoia power-cycle branch only for chip_id <= T8112 | m1n1 1795c4a (GPL, fact) | not limited (J613 has a notch, so it was not hit) | **ported** 6208e8f |
| firmware_iboot_in_range() read past the end of its arrays when the version equalled min or max | own review (same code upstream) | OOB read | **fixed** 5e99ed9 |
| M3 DCP ABI in Linux = fw_compat `14.7.0` (iomfb_v14_7.c); m1n1 kboot sets compat 14.7 | Asahi linux dcp.c; m1n1 529fdad | n/a (no Linux boot) | info |
| J613 DCP firmware image UUIDs: 14.7/14.8.3 `90F849E1-B422-367E-B389-50246F8DEC47`; 26.6.2 (25G83, `mBoot-18000.161.10`) `C042E95C-B9D8-3F0E-94B3-582A08AA6FDD` | aurora kboot_display_handoff.c (MIT), J613-NOTES.md | not checked | candidate: log `/arm-io/dcp/iop-dcp-nub` uuid in hv.log (C2) |
| DCP @0x28ec00000, mbox 0x28ec08000 (AIC 537-540), dcp_dart 0x28d30c000 SID 5, disp_dart 0x28d304000 (AIC 557) SID 0, piodma SID 4; disp regs 0x28c000000/0x28c800000/0x28d320000/0x28d344000/0x28e800000; `apple,iomfb-surfaces = <1 1 0 1>`; `apple,t8122-dcp`,`apple,t8112-dcp` | t8122.dtsi (GPL-2.0+ OR MIT) | fork uses ADT paths `/arm-io/dcp`, `dart-dcp`, `dart-disp0` (DCP booted in EXP-006) | consistent |
| ps_disp_cpu = pmgr 0x2d0700000 + 0x10000 (0x2d0710000) | aurora dcp_soc_t8122 | not used | info |
| t8122 DCP: premultiplied alpha broken (`broken_premult`) | Asahi apple_drv.c | guest layer has no alpha | no impact |
| J613 panel: 290x189 mm, adj-height 181 mm (notch excluded), `apple,max-brightness = 500` nits | t8122-j613.dts | n/a | info |
| J613 notch = 64 rows (2560x1664 -> 2560x1600 notchless, 16:10) | aurora J613-NOTES ("64-row notch"); m1n1 get_notchless_fb() arithmetic: 1664*16/2560=10, 2560*10/16=1600 | guest fb 2560x1664 mirrored full-panel (top 64 rows partly behind notch); fork disables get_notchless_fb ("m1n1_windows HACK") | candidate UX change (C4) |
| Boot surface on Apple panels is x2r10g10b10 (depth 30); aurora iBoot surfaces use FMT_w30r except T8152 | aurora display.c | hv_fb_mirror converts XRGB8888 -> 30-bit with bit replication | consistent; mirror hardware-validated (EXP-20261109-049, owner saw desktop on panel) - not touched |
| Backlight on laptops is set by DCP IOMFB (nits -> PWM lookup, 2..510 nits two-part table) | Asahi dcp_backlight.c (GPL-2.0-only OR MIT) | iBoot interface has no brightness; panel stays at iBoot brightness | needs the IOMFB (14.7 ABI) path: not implementable via dcp_iboot (C5) |
| On J613 the running DCP's `__OS_LOG` buffer (144 KiB, remap == phys) lies in RAM "otherwise handed to the OS" (right after iBoot's boot object) | aurora kboot_display_handoff.c, J613-NOTES.md | port keeps the iBoot DCP running for the mirror; no check that this buffer is outside guest RAM / m1n1 heap | **candidate hazard** (C3) |
| Asahi M3: DCP enabled in Linux 7.3 cycle (sleep, notch area usable); GPU: m1n1 initialises it, first triangle | Asahi progress report 7.3 | — | info |
| Keyboard backlight: pwm-leds on fpwm1 0x2a1044000, period 40000 ns | t8122-j613.dts / t8122.dtsi | hv_kbdlight.c: same address, 960 cycles @24 MHz = 40 us | consistent |

## 4. Findings: audio / GPU / ISP (no code changes)

### Audio (J613)

- Speakers: 4 x TI SN012776 (`"ti,sn012776", "ti,tas2764"`). Left woofer i2c1@0x38,
  left tweeter i2c1@0x39, right woofer i2c3@0x3b, right tweeter i2c3@0x3c. Shared
  shutdown GPIO pinctrl_ap 13 and IRQ pinctrl_ap 12 (level low).
  imon/vmon slots: LW 0/2, LT 8/10, RW 4/6, RT 12/14. dai-link "Speakers" uses mca 0 + 1,
  with tdm idle masks 0x0f0f / 0xf0f0.
- Headphone jack: Cirrus cs42l84 at i2c3@0x4b, reset GPIO pinctrl_nub 17, IRQ pinctrl_ap 173, on mca 2.
- Controllers:
  - i2c1 at 0x2a1014000 (AIC 781), i2c3 at 0x2a101c000 (AIC 783).
  - MCA `apple,t8122-mca` at 0x2a3400000 (0x18000) and 0x2a3300000 (0x30000), AIC 772-775,
    clocks nco 0-4, power domains ps_audio_p and ps_mca0-3.
  - ADMAC `apple,t8122-admac` at 0x2a3200000 (0x34000), 24 channels, AIC 779,
    sio_dart SID 2, ps_sio_adma, reset ps_audio_p.
  - sio_dart at 0x2a1004000 (AIC 792).
- Microphones come through AOP (`apple,t8122-aop-audio`, aop_admac 0x2f4980000).
- Linux status: speakers, jack and microphones work (asahi-audio uses the j413 FIRs).
  speakersafetyd `j613.conf` sets t_limit 140 C per speaker, woofers 4.00 ohm, tweeters 3.72 ohm.
- Windows options:
  1. **Headphone jack first** (cs42l84 + MCA2 + ADMAC). It needs no speaker-protection
     model, so it is the lowest risk.
  2. Speakers: a PortCls WaveRT driver that drives ADMAC/MCA/I2C directly, with an integer
     thermal model fed by the V/I sense data, the same design as NWOAS (J274, one TAS5770L).
     J613 needs 4 amps, the sense path on separate slots, and the j613.conf parameters
     (facts are usable; speakersafetyd is GPL, so do not copy its code).
     Aurora's J414s design (branch j873, `media_handoff.c`) has Windows drivers
     (AppleMcaAudio/AppleAopAudio) that raise their own PMGR domains and install their own
     dart-sio SID 2 domain. Their source was not found in public repos.
  3. Do not play speaker audio without a running thermal model. Asahi enables speakers only with speakersafetyd.
  - Interim option: USB audio once USB works.

### GPU (AGX G15)

- t8122.dtsi on asahi has **no GPU node** (only ps_gfx). Asahi says "m1n1 can now initialise
  the GPU, and the team has drawn a triangle", and that the M3 GPU is "a very significant
  departure" from M1/M2.
- Aurora's J613 m1n1 hands off the T8122 GPU firmware (gfx-asc preloaded by iBoot, uat
  regions) to drm/asahi `m3_board.rs`. Aurora's support table lists J613 GPU (OpenGL,
  Vulkan) as working on their kernel.
- For Windows: paulsmir's MIT WDDM driver targets G13 (M1). The G15 firmware ABI differs,
  so a port is large. Keep the Basic Display (framebuffer) path.

### ISP / camera

- `apple,t8122-isp` at 0x2a4000000 (0x2000000), AIC 311. isp_dart0/1/2 at 0x2a64a8000,
  0x2a64b4000, 0x2a64bc000 (AIC 316).
- Asahi: webcam works on M3. Windows: no driver. Aurora's J414s AppleIsp notes say it must
  ADOPT dart-isp0's inherited TTBR ("installing a fresh L1 would unmap the coprocessor's own
  text"). Useful if this is ever attempted.

## 5. Code changes

Branch `feat/media-eco` (worktree (agent worktree)):

| Commit | Title | Tests |
|---|---|---|
| `5e99ed93e3057fba4bbbda09b174a6c460b42b37` | firmware: know macOS 14.2-27.2 iBoot/mBoot, add firmware_os_in_range() | new `tests/firmware_version_test.c` (parse, compare, equal-bound edges, DCP guard and layout policy on real iBoot strings incl. 14.8.3/26.6.2/unknown) |
| `6208e8f9c91f0477007366aca71e5a67d798338c` | display: no DCP iBoot reconfiguration with OS firmware >= 15.0, fix layer layout pick | same test (policy cases); clang cross-compile of display.c, dcp_iboot.c, firmware*.c, kboot.c, isp.c, startup.c, cpufreq.c |

- New files: `src/firmware_version.{c,h}`. They hold the dependency-free version
  parse and compare code, which is why the host test can use it. The Makefile adds
  `firmware_version.o`.
- `make host-tests`: all 60 pass (59 baseline + firmware_version_test).
- Full link not done. `USE_CLANG=1 make` compiled every C object without errors. The
  Rust part failed because this container has no `aarch64-unknown-none-softfloat` core
  library. There is no aarch64 gcc here.
- Licenses:
  - Version strings come from upstream MIT commits 717054a and 3e354a2 (they cite
    TheAppleWiki). 27.2 comes from GPL a5cbbe8, taken as a fact only.
  - The guard follows 8095415 (MIT). 5e3a756 and 1795c4a are GPL-2.0, taken as facts only.
  - All the code is our own. Each commit message names its upstream commits.
- Behaviour on J313: for OS firmware already in the old table (<= 14.1.1) every branch is
  unchanged. The J313 stub version is not in the ledger. If J313 runs an unknown or 14.2+
  stub, its validated physical DCP path used the 12.3 layout, and 6208e8f changes it.
  Check the `OS FW version:` line before the next J313 physical-display run.
- Other effects of the table: kboot/isp/kboot_gpu switches fall to `default` for the new
  enums, the same as for V_UNKNOWN. On J613, `kboot` would now publish `apple,firmware-version` <14 7 0>
  instead of <0>. That matches Asahi (529fdad). The kboot `>= V13_5` dcpext check is T600x-only.

## 6. Candidates needing hardware runs (not changed)

- **C1 (top): physical DCP with build containing 6208e8f.**
  - Run `--display physical` (or `both`), one variable.
  - Expect `OS FW version: 14.7 (iBoot-10151.140.19.700.2)` early in the log, then
    `display: guest surface scaled ...` / `guest surface active` instead of `0xe00002c2`.
  - Failure: the same 0xe00002c2, or a DCP crash (recovery: cold boot).
  - If it works, Windows renders straight to the panel through DCP. No mirror copy is
    needed, and swaps are possible.
  - If the log shows a 15+/26.x OS firmware, the new guard refuses up front. That means the
    stub is not the Asahi 14.8.3 one, and the mirror stays the path.
- **C2:** log `/arm-io/dcp/iop-dcp-nub` `uuid` and the `/chosen` `firmware-version` in
  `j613 probe`. Compare the UUID with `90F849E1-...` (14.7) and `C042E95C-...` (26.6.2).
- **C3: DCP `__OS_LOG` hazard.** iBoot leaves the panel DCP running and writing its
  144 KiB OSLog into RAM that Aurora found inside the RAM handed to the OS. This port keeps
  that DCP running.
  - Dump the `segment-ranges` of `/arm-io/dcp/iop-dcp-nub` (by segment-names, `__OS_LOG`)
    and check that the physical range is outside the guest window
    `[phys_base 0x10050000000, ram_end 0x103c0000000)`, the low-mem backing
    `0x100a0100000+0x3ff00000` and the m1n1 heap.
  - If it is inside, stage 2 must unmap it (like unmap_carveouts) and the Mu memory map
    must drop it.
  - This could explain random guest memory corruption. It cannot explain SErrors, because
    these are legal DMA writes.
- **C4: notch.** Give the guest 2560x1600 and mirror it at y = 64 (dst base + 64*stride).
  That is Asahi's notchless geometry, and the Windows taskbar and title bars would no
  longer sit under the camera housing. It needs a matching layout/Mu GOP change
  (`virtual_fb_height`), so it is a cross-layer change for the lead.
- **C5: brightness.** Only through DCP IOMFB (14.7 ABI). The MIT pre-relicense upstream
  proxyclient has a Python V14_7 DCP IPC client (2a6de6a, 493aa79) that could be used
  for a proxy experiment. The Asahi brightness table is GPL-2.0-only OR MIT
  (dcp_backlight.c), so it can be taken under MIT.
- **C6 (info for io-usb/power-input):** the MTP 0xe00002c2 with aurora's `power-method 2`
  also fits a firmware-generation mismatch. Aurora's J613 work targets the macOS 26.6.2
  stub; this Air runs the Asahi 14.8.3 stub.

## 7. Ecosystem who's-who (M3 / T8122 and Windows on Apple Silicon)

| Who | Where | What they have | What it offers this port |
|---|---|---|---|
| Asahi Linux (Janne Grunau, James Calligeros, Sven Peter, Sasha Finkelstein, Yureka; GPU RE: Alyssa Millburn, Anna Maniscalco, TellowKrinkle) | https://github.com/AsahiLinux ; blog https://asahilinux.org/2026/11/progress-report-7-3/ | M3 official since 2026-09-06 (installer 14.8.3 stub); DCP on M3 in 7.3 cycle; t8122 dts upstream in 7.4; GPU WIP (triangle) | ground truth for addresses (t8122.dtsi), DCP 14.7 ABI, audio stack and speaker safety facts; m1n1 relicensed GPL-2.0 2026-09-30, so take facts or pre-ce2b8a4 code |
| Aurora Silicon (Satya Benson "satchlj", Eryk Wieliczko, Ryan Murray, Acelogic, LiamRay11, others) | https://github.com/aurora-silicon (m1n1, u-boot, mu, linux, mesa, speakerguardd) | J613 Linux with DCP handoff (14.x and 26.6.2 profiles), GPU firmware handoff (G15), J613 stage 1 for 26.6.2, OSLog reservation, Windows ACPI branches for J813/J516c/J804 (GPU+panel device, DCP mailbox IRQ, FPWM KBL), native-AIC ACPI groundwork, J414s Windows media handoff design | the closest prior art for J613 DCP state (UUIDs, DART SIDs, notch, OSLog), and the only other active Windows-on-Apple-Silicon ACPI work for M2/M3+ boards (MIT m1n1, BSD Mu) |
| omacom / Omarchy-mac (maralcbr, scottjones, chriskearney) | https://github.com/omacom/linux-aurora , https://github.com/omacom/m1n1 , omarchy-mac-pkgs | packaged Aurora kernels for J613: Touch ID, dcpext DP-alt, M3 graphics defaults; issue tracker with J613 logs | J613 logs and quirks (e.g. omarchy-mac-installer #112 DAPF SError, cited earlier) |
| iconidentify/aurora-linux | https://github.com/iconidentify/aurora-linux (issue #35 J613 GPU bring-up) | `--m3-profile=j613-25g83` route | J613 serial logs |
| GehrmannSolutions/omarchy-m3-air | https://github.com/GehrmannSolutions/omarchy-m3-air | J613 Omarchy recipe + dev record (MIT) | another J613 boot.bin recipe/record |
| AppleWOA (amarioguy) | AppleWOA/m1n1_windows, AppleWOA/apple_silicon_platforms_mu | the base of this port (m1n1 HV + Mu, T8122FamilyPkg stub) | upstream of our forks |
| paulsmir/windows-on-m1 | https://github.com/paulsmir/windows-on-m1 (MIT) | J313: WDDM AGX G13 driver (D3D12 FL 12_1), AppleAns native SSD, SPI-HID input, DCP panel | umbrella ancestor; WDDM/GPU-page-table-broker architecture to port when G15 is understood; AppleAns idea for ANS2 |
| cornch-k/NWOAS | https://github.com/cornch-k/NWOAS | J274 (Mac mini M1) Windows: PortCls speaker driver with integer thermal model (MS-PL), WDDM from paulsmir, BCM4378 Wi-Fi | the template for a J613 speaker/jack driver (ADMAC/MCA/I2C from MIT m1n1 proxyclient facts) |
| NT for ASi | https://nt-for-asi.github.io/feature-support/m1/ | M1 Windows feature matrix; AIC HAL extension "needs more work" | native-AIC status |
| xorica27/apple-silicon-windows-aic | https://github.com/xorica27/apple-silicon-windows-aic | AIC HAL-extension research ("removed before Windows 8 RTM") | why an EL2 shim stays |
| 0xFlan/SiliconCamp | https://github.com/0xFlan/SiliconCamp | M4 Windows bring-up, vGIC patches | vGIC comparison |
| Corellium | corellium/linux-m1 (2021) | M1 Linux only; nothing for M3 found | none |
| checkra1n / pongoOS / Project Sandcastle | pongoOS archived 2025-02-10 (konradybcio copy) | checkm8 era (A7-A11/T2) iOS/T2; Sandcastle = Android on iPhone 7 | nothing for M3 (no bootrom exploit for A17/M3-class) |
| Parallels / UTM (VMs) | — | Microsoft-authorized Windows 11 Arm VM on macOS | baseline for comparison only |

## 8. Notes for the lead

- License update acknowledged. Upstream m1n1 has been GPL-2.0 since ce2b8a4
  (2026-09-30, committed 2026-10-02). In these commits, everything after it was used as
  facts only, and the commit messages say so.
- No Mu changes were made, and no GPL code went into Mu.
