# io-usb: NVMe/ANS, PCIe/Wi-Fi power-up, USB/ATC, Type-C, hotplug plan (2026-12-03)

Branch `feat/io-usb` in worktree `(agent worktree)` (base `claude/project-thread-3mo34x` @ 98842aa).
`make host-tests` passes (baseline passed too; 59 C tests + rust). Changed C files pass
`clang --target=aarch64-none-elf -fsyntax-only` with the m1n1 CFLAGS. No aarch64 gcc in the
sandbox, so there was no full cross build (ld.lld is installed, but I did not run the Makefile cross build).

## Sources (fetched 2026-12-03)

| Source | Rev / date | License |
|---|---|---|
| AsahiLinux/m1n1 main (git clone, (local clone)) | 5d915bad, 2026-11-25 | **GPL-2.0 since ce2b8a43 (2026-09-30)**, MIT before |
| AsahiLinux/linux branch `asahi` (blob-less clone since 2025-09, (local clone); raw files in (local clone)) | 201be96df5, 2026-11-16 | drivers GPL-2.0; DTS GPL-2.0+ OR MIT |
| drivers/phy/apple/atc.c, drivers/usb/dwc3/dwc3-apple.c, drivers/usb/typec/tipd/{core.c,tps6598x.h,spmi.c}, drivers/nvme/host/apple.c, drivers/pci/controller/pcie-apple.c, drivers/soc/apple/sart.c, drivers/pinctrl/pinctrl-apple-gpio.c | same | GPL-2.0 (facts only, no code copied) |
| arch/arm64/boot/dts/apple/t8122.dtsi, t8122-jxxx.dtsi, t8122-j613.dts | same | GPL-2.0+ OR MIT |

Note: the GitHub REST API is blocked in this sandbox. I used git clone and raw.githubusercontent.com instead.

**License finding (sent to main already):** upstream m1n1 moved to GPL-2.0 on 2026-09-30
(ce2b8a43 "all: Relicence under the terms of the GNU General Public License v2"). BRIEF.md
says "m1n1 upstream = MIT". That holds only for commits before ce2b8a43. The fork already
has GPL-2.0-or-later files: pcie.c, which 846699f says it took from upstream, and tps6598x.c, adt.c and dcp/* carry the same tag. The commit ported here
predates the relicensing (MIT).

## m1n1 upstream commits since the fork, my subsystems

The fork is a squashed tree, so there is no fork-point commit. Instead I checked each
upstream commit since 2025-01 that touches pcie/usb/usb_dwc3/tps6598x/kboot_atc/sart/nvme/pmgr
with `git apply --check -R` against the port.

| Upstream commit | In port? | Relevance to J613 Windows |
|---|---|---|
| 980fbbf5 pcie unused ports (2026-11-01), 0f221fc7, 5e9a6894 | yes (pcie.c in sync except pcie_get_port) | - |
| **b0cdce10 / 0e77db5b / 1aead9e7 nvme TCB + chicken bit (2026-08-06, MIT)** | **no** | **ported: c346dca** |
| 34925643 nvme cdw12 1 block | equivalent (port uses blocks-1) | - |
| 53f8ee9b / 543667fe nvme T8132 reg[9] | no | M4 only (ADT `nvme-secure-bar`), not T8122 |
| 9bfdf8ae SARTv4, 374f261b SARTv0, 9eeefda4 | no | T8122 is SARTv3 (`apple,t6000-sart`; EXP-009 log "SARTv3 sart-ans"); v3 allow flags unchanged (0xff) |
| bcee7f25 / 193c75e7 / 169f73b1 / 639e0506 / f560eed8 / 5d915bad kboot_atc t8122 tunables, USB4 | no | only matters for booting Linux (kboot FDT). The Windows path never runs kboot_atc |
| 940439b9 usb USB2PHY constants | no | m1n1's own USB2 bring-up. Same final register values; readability only |
| ef33092c/aa034e12/a8780959 tps6598x SPMI, bc8c54c4 | port has its own SPMI transport (PR #2) | already handled |
| 1a0e81f9/7bd12d86/5130a9ad/04bad8c9 debugusb | no | Apple debug-USB / DockChannel console. Not my scope (core-soc?) |
| e321738e skip i2c IRQ restore on M3 | equivalent (port restores via SPMI) | - |

## Linux (asahi) 2026 changes, my subsystems

- atc.c: 92f84e3d87 "Add initial M3 series support" (2026-07-25), 6bc133d640 DUMMY pipehandler,
  ce5caa745f/13c3e8e518 USB4. dwc3-apple.c: **no change since 2025-09** in the asahi branch.
- tipd: 182351610f sn201202x (ACE3) over SPMI "logical register" interface (2026-08-06);
  irq_mask1 = POWER_STATUS_UPDATE | DATA_STATUS_UPDATE | PLUG_EVENT; cd321x_* handlers.
- nvme-apple: 8ce883fd06 / 94dd580493 / cc0fec9b42 / ea2160c7b7 (2026-08-06, upstream 7.3).
- dts: f12cfb01a4 PCIe nodes (2026-11-05), f73f4aacfd PCI pwren GPIOs, 52f7622cc8
  `ps_apcie_phy_sw` always-on (macOS never turns it off), 4d9767d5f5 usb/atcphy nodes.

## Findings

| Fact | Source | Port | Verdict |
|---|---|---|---|
| ANS: from macOS 15 firmware the 0x24008 "PRP NULL check" control register is gone and **any access SErrors** | Linux 8ce883fd06 msg; m1n1 1aead9e7 | nvme_init cleared 0x24008 bit 11 | **changed (c346dca)**. Latent SError if the Air's system firmware is (or gets) ≥ macOS 15; the Air's ANS firmware version is not recorded anywhere I could find |
| NVMMU TCB: opcode always 0 (macOS), dma_flags = TO/FROM by opcode bit 0, 0 when PRP1 == 0 | m1n1 b0cdce10, 0e77db5b; Linux 94dd580493, cc0fec9b42 | opcode = NVMe opcode, dma_flags = 3 | **changed (c346dca)**, host test `nvme_tcb_test` |
| Admin queue buffers must be 4K-aligned (macOS 15 fw) | Linux ea2160c7b7 | identify uses memalign(4K); I/O path rejects unaligned | OK |
| T8122 NVMe: `apple,t8122-nvme-ans2` → t8103 ANS2 path, reg "nvme" 0x30dcc0000, SART 0x30dc50000 (v3), IRQ 742 | t8122.dtsi | ADT-driven, logs "nvme: initialized at 0x30dcc0000" | OK |
| pcie0: ECAM 0x580000000, port0 0x594008000, phy0 0x59e00c000, PERST# AP 187 low, pwren SMC GPIO 13 high, DART pcie0_dart sid 1 for RID 0x100, ranges 0xc0000000 → 0x5c0000000, `apple,t6020-pcie` hw (PERST 0x82c, RID2SID 0x3000, no PHY_LANE_CTL, no PORT_REFCLK → PHY REFCLKCGEN) | t8122.dtsi, t8122-jxxx.dtsi, pcie-apple.c t602x_hw | wlan.c same values | OK |
| Link-up order: APPCLK_EN, PERST# assert, pwren, refclk REQ0/ACK0, REQ1/ACK1, REFCLKEN, 100 ms (pwren), PERST_OFF + PERST# release, 100 ms, PORT_STATUS ready, REFCLKCGEN, clear APPCLK_CGDIS, RID2SID, LTSSM start | pcie-apple.c setup_link/setup_port | wlan.c link_up() same order | OK |
| CLKREQ# pins 183..186 muxed to function 1 by pinctrl | t8122.dtsi pcie_pins | not touched (relies on iBoot) | candidate. **54dc176** logs pin 183 (read-only) |
| `ps_apcie_phy_sw` must stay on | Linux 52f7622cc8 | m1n1 never powers it off; pcie_shutdown() only clears port/PHY bits | OK (don't add a power-off) |
| hv_init() calls pcie_shutdown() | port hv.c:235 | Wi-Fi probe/boot runs after hv.init() (run_uefi.py:278 vs :521) and after hv_init in standalone | OK, ordering safe |
| ATC USB2 power-off order: USBCTL mode→ISOLATION, SIDDQ, PORT_RESET, RESET, clear APB_RESET_N, MISCTUNE gates | atc.c atcphy_usb2_power_off | usb_guest_reset_seq.c same order. USBCTL is written whole (=4) where Linux does a RMW of bits 2:0 | OK (minor) |
| USB2 power-on: SIG VBUS force, -SIDDQ, -RESET, -PORT_RESET, **T8122: core+0 EVT_USB2_CTL \|= LOAD_CNT\|EVT_EN**, +APB_RESET_N, -gates, USBCTL=RUN | atc.c atcphy_usb2_power_on | same; core = usb2phy+0x570000 (0xb02a90000→0xb03000000, matches t8122.dtsi atcphy1 regs) | OK |
| EVT_USB2_CTL is written while the ATC core may be asleep (Linux power_on calls usb2_power_on before waking SLEEP_SMALL/BIG) | atc.c | port writes without waking core | consistent with Linux |
| dwc3 reset = pipehandler AON_GEN: assert = clear RESET_N, set FORCE_CLAMP_EN; deassert = clear clamp, set RESET_N | atc.c | same | OK |
| Connect order: typec_mux_set (atcphy power_on incl. USB2) → role switch → usb2 set_mode(HOST) → DWC3 reset deassert → dwc3 core init → CIO regs → PRTCAP host → SUSPHY → usb3 set_mode → xhci | tipd cd321x_update_work, dwc3-apple.c dwc3_apple_init | port: PHY on → SIG_HOST → release DWC3 → Mu core init (CIO 0xcd38/0xcd3c/0xcd40 values identical) → Windows HCRST | **ordering still matches** (SIG_HOST before DWC3 release is the part Linux insists on) |
| Linux enables GUSB2PHYCFG/GUSB3PIPECTL SUSPHY before host init, "required ... to switch dwc3's PIPE interface to USB3 PHY" | dwc3-apple.c | not set (Mu init) | not needed for USB2-only/dummy PIPE. Candidate only if USB3 is ever wanted |
| Disconnect: role NONE (dwc3 exit + reset assert + usb2 off) then mux SAFE (atcphy power_off). Everything stays off until the next cable | dwc3-apple.c, tipd | hotplug redoes the full ordered reset on attach/detach/replug via Windows HCRST | acceptable; detach leaves the PHY on in host mode (harmless, next event resets again) |
| Role: Linux takes USB role from DATA_STATUS USB2/USB3 connection + USB_DATA_ROLE | tipd core.c | usbhp key: PLUG_PRESENT, CONN_STATE, STATUS DATAROLE, DATA_STATUS bits 0/4/5. Masks match tps6598x.h | OK. The port always brings the port up as host, even if the Air is the UFP (not relevant for a stick) |
| xHCI IRQ for guest port = AIC 1030, DWC3_1 0xb02280000, DARTs 0xb02f00000/0xb02f80000 IRQ 1034 | t8122.dtsi | same | OK |
| sn201202x needs SPMI "select logical register" + completion | Linux spmi.c | handled by the earlier tps6598x work (not re-checked) | out of scope |

## Code changes (branch feat/io-usb)

1. **c346dca** nvme: macOS TCB contents, drop the PRP NULL check chicken bit.
   - Ported from m1n1 upstream b0cdce10, 0e77db5b, 1aead9e7 (MIT, pre-relicense; Sven Peter).
   - New `src/nvme_tcb.h` (struct + `nvme_tcb_fill`), `tests/nvme_tcb_test.c` added to run_host_tests.sh.
   - Not hardware-tested. The old values work on this Air's current ANS firmware, and every Windows
     disk I/O goes through this path. Ship it only as a single-variable hardware run (see below).
2. **54dc176** wlan: log port 0's CLKREQ# pin mux before link bring-up. Read-only, no behaviour change.

## Candidates needing hardware runs

1. **NVMe TCB change (c346dca)**: one run with only this change. Checkpoint: "nvme: initialized at
   0x30dcc0000", Windows boots from the SSD, no "command failed with status" / "NULL_PRP" lines in the
   ANS syslog. Recovery: previous build. If the lead does not want to risk the SSD path, hold the commit.
   It still matters before any macOS 15+ firmware update of the Air (otherwise nvme_init SErrors).
2. Record the Air's iBoot/system firmware version (ADT `/chosen` `firmware-version` or
   `system-firmware-version`) in EXPERIMENTS so the macOS-15 firmware question is answered.
3. Wi-Fi EXP-057: read the new "wlan: CLKREQ# pin 183 = ... (periph function N)" line. If N != 1 and
   the refclk/link fails, the next step is to set PERIPH=1 on pin 183 like Linux pinctrl.
4. USB ordered reset / hotplug (EXP-052, J613-USB-HOTPLUG.md): Linux has not changed dwc3-apple or the
   USB2 part of atc.c for T8122 since the port copied the order, so the plan stands. Nothing to change.
