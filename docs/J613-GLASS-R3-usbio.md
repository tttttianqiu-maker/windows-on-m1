# Glass round 3: USB, PCIe/Wi-Fi, Bluetooth, RTC/wake (agent usbio)

Scope: what aura, Glass and Aurora Linux show about USB (DWC3/ATC/Type-C), PCIe, Wi-Fi,
Bluetooth and RTC/wake on T8122, what of it applies to m1n1 + Mu + Windows here, and what
was built. Everything new is opt-in, off by default, behind one switch: `j613 usbio`.
"Unverified" marks facts not seen on this Air.

## Sources

| Repo | Revision | Files | Licence | Used as |
| --- | --- | --- | --- | --- |
| aurora-silicon/aura | 416c096bad67 (main; brief named 877f317a) | src/kboot_atc.c, src/pcie.c | MIT AND GPL-2.0-only | facts only |
| aurora-silicon/aura | 416c096bad67 | docs/j613-rtc-alarm.md | (none stated) | facts only |
| aurora-silicon/aura | 416c096bad67 | tools/prepare_j613_rtc.py | GPL-2.0-only | facts only |
| aurora-silicon/aura | 416c096bad67 | tests/python/test_dcp_typec_routes.py | MIT | read, nothing needed |
| aurora-silicon/aura | ffd7c271, 355cf239, 6e799cbb, 9c8ed4f6 | commits named in the brief | as above | reviewed |
| aurora-silicon/Glass | ba7ea4ba350a | drivers/AppleUsbDwc3, AppleTypeC, AppleUsb4, ApplePcie, AppleBcmWifi, AppleBcmBluetooth, AppleBcmCommon, AppleXhciAffinity, AuroraUsbBot | MIT (SPDX in every file checked) | design input; no code copied this round |
| aurora-silicon/linux | 69fdc8514959 | drivers/phy/apple/atc.c | GPL-2.0 OR BSD-2-Clause | facts only |
| aurora-silicon/linux | 69fdc8514959 | drivers/usb/dwc3/dwc3-apple.c, drivers/pci/controller/pcie-apple.c | GPL-2.0 | facts only |
| aurora-silicon/linux | 69fdc8514959 | drivers/bluetooth/hci_bcm4377.c, drivers/rtc/rtc-macsmc.c | GPL-2.0-only OR MIT | facts only (no code copied) |
| aurora-silicon/linux | 69fdc8514959 | arch/arm64/boot/dts/apple/t8122.dtsi, t8122-jxxx.dtsi | GPL-2.0+ OR MIT | facts only |

## What applies and what does not

| Item | Verdict |
| --- | --- |
| aura 9c8ed4f6 / j713-dwc3-default-tunables-t8122: DRD default tunables after a DWC3 reset | Already ported in round 2 (m1n1 0d46666, `j613 usb tunables`). |
| dwc3-apple.c order gbl-default, **gbl-host**, cio, dbg, cfg-host, link, ausbc; aura fills `apple,tunable-gbl-host` from ADT `tunable_DRD_USB31_GBL_HOST` (aura lists it, and CFG_HOST, for J614s only) | Ported as opt-in `gblhost` (below). Whether the J613 ADT has GBL_HOST is **unverified**; the run prints the inventory. cio/cfg-host/ausbc: other blocks, not ported (no USB4/CIO here, block bases unverified). |
| atc.c `atcphy_t8152_usb2_reset`: eUSB2 PHY power-cycle when SIG.HOSTDISCONNECT (bit 24) stays set after the PD chip reset the repeater | **Does not apply as is**: Linux runs it only when the PHY node has a "usb2evt" region and is CIO-only; t8122.dtsi atcphy1 has no "usb2evt". It also needs USB2EVT_UTMI_CNT (+0x20 of usb2evt), offset unknown on T8122. A PHY power-cycle with the DWC3 running crashed this SoC before (EXP-20261107-032). Only the bit is logged now (`diag`). It is also set in host mode with nothing plugged in (SIG 0x1c1700f, EXP-20261107-034), so it means something only right after an attach. |
| aura ffd7c271 "pcie: leave the radio host's ordinary ports to the OS", 355cf239 hyphen alias | Linux FDT handoff only; m1n1 here does not hand a DT to Windows. Not applicable. |
| aura 6e799cbb per-port DBI advance | m1n1 wlan.c already advances config_base on skipped ports. Nothing to do. |
| aura pcie.c T8122 PHY values | Same as ours (pcie_phy_up 0x200). Nothing to do. |
| Linux `supports-clkreq` | ASPM only. Not relevant while m1n1 owns the link. |
| Glass AppleUsbDwc3 | Scaffold, nothing to port. |
| Glass AppleTypeC, AppleUsb4 | T6031/T8142 profiles; TPS6598x codecs come from m1n1's MIT tps6598x.c, which we already have. Nothing new for T8122. |
| Glass ApplePcie | Not a working driver (its README says so); Windows here sees Mu's emulated root. |
| Glass AppleBcmWifi | WiFiCx driver for 4433/4434; backplane handoff blocked per its README. Our Wi-Fi runs in m1n1 with virtio-net to Windows; not ported. |
| Glass AppleXhciAffinity | INF only: `Interrupt Management\Affinity Policy` DevicePolicy=3 on ACPI\PNP0D15 (J414s). Candidate note for our xHCI node (unverified that it helps). |
| Glass AuroraUsbBot | INF for one USB stick. Not relevant. |
| Glass AppleBcmBluetooth | Design input for the Bluetooth plan below. |

## What was ported / built (commits)

m1n1_windows, branch glass3/usbio:
- 1ad50d1e8b10 `bt: pure decoder for the BCM4388 Bluetooth PCIe function` (src/bt_pci_probe.c,
  host test tests/bt_pci_probe_test.c).
- b7edd94d6ddc `usbio: opt-in USB diag lines, ADT host globals list, Bluetooth probe`
  (src/hv_usbio.c/.h, usb.c, hv_usb_hotplug.c, usb_guest_reset_seq.c/.h, proxy op 0xc29).
- 1c36b8835037 `proxyclient: hv_usbio() for P_HV_USBIO 0xc29`.

windows-on-m1, branch glass3/usbio: tools/j613/usbio.py (switch + ADT tunable inventory),
run_uefi.py (two small blocks), scripts/j613 (`usbio` case), tests/test_j613_usbio.py, this
document; config/j613-standalone.conf.example gains the missing `usb_tunables=off`.

## Switch and log lines

`j613 usbio diag|gblhost|bt [...]|off` (firmware/usbio or `J613_USBIO`), m1n1 P_HV_USBIO 0xc29.
`j613 usbio` alone shows the state.

- `diag` (read-only): with `j613 usb reset` (or `tunables`): `usb: diag: before ordered reset
  U2 USBCTL=.. CTL=.. SIG=.. HOSTDISCONNECT=n aon=.. EVT_USB2_CTL=..` and the same `after
  ordered reset`. With `j613 usb hotplug watch|on`: at `hpm1 initial` and each `event #N`, the
  PHY line plus `usb: diag: <event> PORTSC1=.. (CCS n PLS n) PORTSC2=..`. run_uefi also
  prints `usbio: ADT /arm-io/usb-drd1 tunable_...: N bytes, entries N, max offset ..` for every
  tunable property of usb-drd1/atc-phy1 (ABSENT / MALFORMED / not used by m1n1).
- `gblhost` (writes, only with `j613 usb tunables`): after the default globals list, the
  checked `tunable_DRD_USB31_GBL_HOST` list at dwc3+0xc100. Missing or malformed: `usb: DRD
  tunables: tunable_DRD_USB31_GBL_HOST missing|malformed ...; host list skipped`, the three
  defaults still apply. Success: `usb: DRD tunables applied: gbl N, gbl-host N, dbg N, link N`.
- `bt` (needs `j613 wifi probe` or `boot` in the same run): after the Wi-Fi bring-up,
  `bt: 01:00.1 14e4:5f72 ...`, BAR sizes against 64 KiB/16 MiB, bridge windows, MSI/PM/PCIe
  capabilities, config windows 0x70..0x88, `bt: port0 RID2SID[i] = ...`, ADT
  /arm-io/bluetooth property names and sizes (values not logged), `/chosen
  mac-address-bluetooth0` present/absent, last line `bt: probe OK`. The only writes are the
  standard BAR sizing of the Bluetooth function itself while its memory decoding is off,
  with the old values put back. It never boots, resets, powers or maps the function.

## Bluetooth for Windows: design

Facts: BCM4388 Bluetooth is PCIe function 01:00.1, ID 14e4:5f72 (t8122-jxxx.dtsi
`bluetooth@0,1`, board-type apple,dnieper). hci_bcm4377.c: BAR0 64 KiB, BAR2 16 MiB;
otp_offset 0x415c, bar2_offset 0x200000, BAR0 windows 0x18002000 / 0x18109000, core2 window
0x18106000; config windows at 0x70/0x74/0x78/0x80/0x84, subsystem control 0x88; MSI is
required (INTx storms); on BCM4388 the Wi-Fi function must be bound first. pcie0 iommu-map
`<0x100 &pcie0_dart 1 1>` (mask 0xff00): 01:00.1 uses DART stream 1. Glass AppleBcmBluetooth
(MIT) is hardware-verified on a J414s BCM4388 C0 and gives Windows `MS_BTHX_BTHMINI` with
IOCTL_BTHX_*.

Ruled out: passing the function through to a Glass-style Windows driver. That driver needs
the DART shared with Wi-Fi (m1n1 owns it), MSI through an interrupt controller m1n1 does not
emulate, and aura hypercalls.

Plan (each step separately opt-in, `bt` stays read-only until then):
1. Done: `j613 usbio bt` probe. It confirms the IDs, BAR sizes and MSI on this Air, and
   shows whether 01:00.1 has a RID2SID entry. m1n1 wlan.c programs only requester 0x100 today.
2. m1n1: RID2SID entry for 0x101 (VALID | sid 1 << 16 | rid, port+0x3000+4*i), BARs
   assigned inside the root port window next to Wi-Fi (window may need to grow), DART stream 1
   mapped, then the hci_bcm4377 boot order: Wi-Fi first, then the BT function, polled by m1n1
   (no MSI needed for m1n1 polling). Firmware brcmbt4388*.bin/.ptb from the owner's macOS
   (like `j613 wififw`), board "dnieper" (unverified for J613), calibration "taurus" blob from
   the ADT /arm-io/bluetooth node (property name **unverified**: the probe lists them).
3. m1n1 to Windows: an HCI mailbox page like the AVHD page (command/event/ACL rings, one
   vINTID through the DSDT; Mu change for the coordinator: one ACPI device with that page
   and GSIV, `_HID` new), and a small KMDF BTHX miniport adapted from Glass's MIT BTHX layer,
   with its source comment. MSVC /W4 /WX and Code Analysis like AppleMtpInput.

## RTC and wake

Facts (aura docs/j613-rtc-alarm.md, tools/prepare_j613_rtc.py, rtc-macsmc.c, our
hv_j613_rtc*.c): time = CLKM (SMC, 48-bit at 32768 Hz) + PMU cell rtc-offset at 0xf900 (6
bytes, pmic@e on SPMI 0x2e4714000). Alarm cells: rtc-ctrl 0xf800 (1 byte), rtc-alarm 0xf808
(4), rtc-alarm-mask 0xf80e (1); the alarm is SPMI IRQ 2, the SPMI controller's AIC parent is
IRQ 437. On J613 Linux s2idle with an RTC alarm worked for 60 s to 1800 s; every real wake
came in as IRQ 93. SMC wake reasons: 0 power button, 8 lid, 9 codec, 11 charger, 13 Wi-Fi/BT,
22 trackpad/keyboard, 40-45 AC/USB, 48 RTC; the sleep node has wake-enable <155 208>. WoWLAN
deep-hot-resume worked 25/25 (Linux). aura diag/j613-sleep-commit-state is macOS deep-sleep
research (PMGR table, PMP, SMC sleep keys); not a working path.

What sleep would need here (not built): Windows on ARM wants Modern Standby (S0 low-power
idle). With m1n1 underneath, (1) Windows idles in WFI (how m1n1 traps it on this build: unverified); (2)
m1n1 quiesces what it owns (NVMe/ANS, MTP, Wi-Fi, display) on a guest request, e.g. PSCI
SYSTEM_SUSPEND or a DSDT method; (3) wake sources: lid/power button (already through `j613
lid`), RTC alarm (PMU cells + SPMI IRQ 2, m1n1 would have to own the SPMI IRQ), SMC wake
reason read back; (4) the SoC deep-sleep commit, which nobody has for T8122 outside macOS.
A first useful step would be an ACPI Time and Alarm device (ACPI000E) backed by m1n1's RTC
and alarm cells for wake timers, without real SoC sleep. Writing the alarm cells is a PMU
write, so it needs the owner's yes before any test.

## Hardware check

1. `j613 usb reset` (or `tunables`), `j613 usb hotplug watch`, `j613 usbio diag`, `j613 go`.
   In hv.log: `usb: diag: before/after ordered reset` once per Windows xHCI reset; at a plug
   and unplug: `usb: diag: event #N ...` with PORTSC CCS. Report HOSTDISCONNECT and CCS for
   attach and detach. run_uefi output: the `usbio: ADT` inventory (is GBL_HOST there?).
2. Only if GBL_HOST is listed and well-formed: `j613 usb tunables`, `j613 usbio diag gblhost`.
   Expect `gbl-host N` in the applied line; compare USB under Windows with step 1.
3. `j613 wifi probe`, `j613 usbio bt`: expect `bt: probe OK`, `14e4:5f72`, BAR sizes `match`,
   MSI present, and note the RID2SID lines and the ADT property list.
4. `j613 usbio off` afterwards.
